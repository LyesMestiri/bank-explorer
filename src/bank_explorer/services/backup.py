"""Consistent copies of the database, safe while the app is running.

SQLite's online backup API copies a coherent snapshot even during a sync. The
copy is written to a temporary file (mode 600), checked, then renamed, so a
power cut never leaves a half-written file under a backup name. Older copies
beyond `keep` are removed. Only files this module named are ever deleted.
"""
from __future__ import annotations

import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path

NAME_RE = re.compile(r"bank-explorer-(\d{8}-\d{6})\.db")
DEFAULT_KEEP = 14


class BackupError(Exception):
    pass


def existing(dest: Path) -> list[Path]:
    """Backups made by this module, oldest first."""
    if not dest.is_dir():
        return []
    return sorted(p for p in dest.iterdir() if NAME_RE.fullmatch(p.name))


def last_date(dest: Path) -> str | None:
    """Local date (YYYYMMDD) of the newest backup."""
    found = existing(dest)
    return NAME_RE.fullmatch(found[-1].name).group(1)[:8] if found else None


def backup(db_path: Path, dest: Path, keep: int = DEFAULT_KEEP,
           now: datetime | None = None) -> Path:
    if not db_path.is_file():
        raise BackupError("No database to back up.")
    if keep < 1:
        raise BackupError("keep must be at least 1.")
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    final = dest / f"bank-explorer-{stamp}.db"
    tmp = dest / f".{final.name}.tmp"
    os.close(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
    try:
        src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise BackupError("The copy failed its integrity check.")
        finally:
            dst.close()
            src.close()
        os.chmod(tmp, 0o600)
        os.replace(tmp, final)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    for old in existing(dest)[:-keep]:
        old.unlink()
    return final
