"""Sync runs: one entry per sync (counts and error codes only), and the daily schedule.

The scheduler is a single daemon thread started by `web --setup`. Every minute it
checks whether today's sync time has passed with no sync started since then
(whatever started it: schedule, button or CLI); if so it runs one. A machine that
slept through the time therefore catches up once when it wakes, never twice.
"""
from __future__ import annotations

import re
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, time as dtime, timezone

from .. import store
from ..config import Config
from . import backup
from . import sync as sync_service

BACKUP_HOUR = 3  # local time; the copy is made at the first check after it
TIME_RE = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
_lock = threading.Lock()  # one sync at a time in this process


class Busy(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --- settings ------------------------------------------------------------

def get_setting(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_sync_time(conn: sqlite3.Connection, value: str | None) -> None:
    """'HH:MM' (local time) or None to turn the daily sync off."""
    if value is None:
        conn.execute("DELETE FROM settings WHERE key = 'sync_time'")
    elif TIME_RE.fullmatch(value):
        conn.execute("INSERT INTO settings VALUES ('sync_time', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (value,))
    else:
        raise ValueError("Heure attendue au format HH:MM.")
    conn.commit()


# --- run log -------------------------------------------------------------

@dataclass
class Run:
    id: int
    started_at: str
    finished_at: str | None
    trigger: str
    accounts: int
    new_operations: int
    errors: int
    detail: str

    @property
    def running(self) -> bool:
        return self.finished_at is None and not self.interrupted

    @property
    def interrupted(self) -> bool:
        """Never finished and started over an hour ago: the process was stopped mid-sync."""
        if self.finished_at is not None:
            return False
        age = datetime.now(timezone.utc) - datetime.fromisoformat(self.started_at)
        return age.total_seconds() > 3600


def recent(conn: sqlite3.Connection, n: int = 10) -> list[Run]:
    try:
        rows = conn.execute("SELECT id, started_at, finished_at, trigger, accounts, new_operations, "
                            "errors, detail FROM sync_runs ORDER BY id DESC LIMIT ?", (n,)).fetchall()
    except sqlite3.OperationalError:  # database older than migration 3 (read-only viewer)
        return []
    return [Run(*r) for r in rows]


def _detail(report: sync_service.SyncReport) -> str:
    return "\n".join(f"{a.alias}: {a.error}" if a.error else f"{a.alias}: {a.new_operations} new"
                     for a in report.accounts)


def run_sync(cfg: Config, client, trigger: str, aliases: list[str] | None = None,
             since: str | None = None, backfill: bool = False) -> sync_service.SyncReport:
    """Sync and log the run. Raises Busy if a sync is already running in this process."""
    if not _lock.acquire(blocking=False):
        raise Busy
    try:
        conn = store.connect(cfg.db_path)
        try:
            run_id = conn.execute("INSERT INTO sync_runs (started_at, trigger) VALUES (?, ?)",
                                  (_now(), trigger)).lastrowid
            conn.commit()
            try:
                report = sync_service.sync(cfg, client, conn, aliases, since, backfill)
            except Exception as exc:
                # Error class only: an API or key message could carry details.
                conn.execute("UPDATE sync_runs SET finished_at = ?, errors = 1, detail = ? WHERE id = ?",
                             (_now(), f"failed: {type(exc).__name__}", run_id))
                conn.commit()
                raise
            conn.execute(
                "UPDATE sync_runs SET finished_at = ?, accounts = ?, new_operations = ?, errors = ?, "
                "detail = ? WHERE id = ?",
                (_now(), len(report.accounts), sum(a.new_operations for a in report.accounts),
                 report.errors, _detail(report), run_id))
            conn.commit()
            return report
        finally:
            conn.close()
    finally:
        _lock.release()


# --- daily schedule ------------------------------------------------------

def due(sync_time: str | None, last_start_utc: str | None, now: datetime) -> bool:
    """`now` is local time (naive). True once today's time has passed with no sync since."""
    if not sync_time:
        return False
    hh, mm = map(int, sync_time.split(":"))
    slot = datetime.combine(now.date(), dtime(hh, mm))
    if now < slot:
        return False
    if not last_start_utc:
        return True
    last_local = datetime.fromisoformat(last_start_utc).astimezone().replace(tzinfo=None)
    return last_local < slot


class Scheduler:
    def __init__(self, cfg: Config, client, interval: float = 60.0):
        self.cfg, self.client, self.interval = cfg, client, interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def backup_tick(self, now: datetime | None = None) -> bool:
        """One database copy per day, from BACKUP_HOUR (local time) on; caught up if missed."""
        now = now or datetime.now()
        if now.hour < BACKUP_HOUR or not self.cfg.db_path.exists():
            return False
        dest = self.cfg.backups
        if backup.last_date(dest) == now.strftime("%Y%m%d"):
            return False
        backup.backup(self.cfg.db_path, dest, self.cfg.backup_keep, now)
        return True

    def tick(self, now: datetime | None = None) -> bool:
        """Run the sync if due. Returns True if a sync was started."""
        conn = store.connect(self.cfg.db_path)
        try:
            sync_time = get_setting(conn, "sync_time")
            last = conn.execute("SELECT MAX(started_at) FROM sync_runs").fetchone()[0]
        finally:
            conn.close()
        if not due(sync_time, last, now or datetime.now()):
            return False
        try:
            run_sync(self.cfg, self.client, "schedule")
        except Busy:
            return False
        except Exception:
            pass  # logged in sync_runs; try again tomorrow
        return True

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            for job in (self.tick, self.backup_tick):
                try:
                    job()
                except Exception:
                    pass  # never kill the thread (database briefly locked, disk full, etc.)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="bank-explorer-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


def start_in_background(cfg: Config, client, trigger: str = "manual") -> bool:
    """'Sync now' from the web page. False if a sync is already running."""
    if _lock.locked():
        return False

    def work():
        try:
            run_sync(cfg, client, trigger)
        except Exception:
            pass  # recorded in sync_runs (or Busy: another sync won the race)

    threading.Thread(target=work, name="bank-explorer-sync-now", daemon=True).start()
    return True
