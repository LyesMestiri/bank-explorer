"""Synchronisation with the bank API. No printing: callers format the results.

Results carry counts, aliases and dates only, never labels or amounts.
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from .. import store
from ..api import ApiError
from ..config import Config, all_accounts, load_state
from . import accounts as accounts_service
from . import logos
from .merge import merge_sources
from .status import days_left

FALLBACK_DAYS = (548, 455, 395, 365, 270, 180, 89)


@dataclass
class AccountSync:
    alias: str
    new_operations: int = 0
    balances: int = 0
    since: str = ""
    error: str | None = None


@dataclass
class SyncReport:
    accounts: list[AccountSync] = field(default_factory=list)
    expiring: list[tuple[str, int]] = field(default_factory=list)  # (bank, days left)
    logos_saved: int = 0

    @property
    def errors(self) -> int:
        return sum(1 for a in self.accounts if a.error)


class NoMatchingAccount(Exception):
    pass


def select_accounts(state: dict, aliases: list[str] | None) -> list[dict]:
    accounts = all_accounts(state)
    if aliases:
        accounts = [a for a in accounts if a["alias"] in aliases]
        if not accounts:
            raise NoMatchingAccount
    return accounts


def fetch_deepest(client, uid: str, max_days: int):
    """Ask for the longest history the bank accepts: try max_days, then
    shorter steps on each client error (banks reject too-old date_from)."""
    depths = [max_days] + [d for d in FALLBACK_DAYS if d < max_days]
    for i, days in enumerate(depths):
        start = (date.today() - timedelta(days=days)).isoformat()
        try:
            return start, client.transactions(uid, start)
        except ApiError as exc:
            if not 400 <= exc.status < 500 or i == len(depths) - 1:
                raise
    raise AssertionError("unreachable")


def expiring_consents(cfg: Config, state: dict) -> list[tuple[str, int]]:
    out = []
    for sess in state["sessions"].values():
        if sess.get("valid_until"):
            left = days_left(sess["valid_until"])
            if 0 <= left <= cfg.renew_warning_days:
                out.append((sess["bank"], left))
    return out


def sync(cfg: Config, client, conn: sqlite3.Connection, aliases: list[str] | None = None,
         since: str | None = None, backfill: bool = False) -> SyncReport:
    state = load_state(cfg.state_file)
    report = SyncReport()
    for acc in select_accounts(state, aliases):
        alias = acc["alias"]
        result = AccountSync(alias)
        report.accounts.append(result)
        accounts_service.mirror(conn, acc)
        if acc["valid_until"] and days_left(acc["valid_until"]) < 0:
            result.error = "consent expired"
            continue
        try:
            result.balances = store.insert_balances(conn, alias, client.balances(acc["uid"]))
            last = store.last_booking_date(conn, alias)
            if since:
                result.since = since
                txs = client.transactions(acc["uid"], since)
            elif last and not backfill:
                result.since = (date.fromisoformat(last)
                                - timedelta(days=cfg.overlap_days)).isoformat()
                txs = client.transactions(acc["uid"], result.since)
            else:
                result.since, txs = fetch_deepest(client, acc["uid"], cfg.initial_history_days)
            result.new_operations = store.insert_transactions(conn, alias, txs)
            merge_sources(conn, alias)  # PDF rows that the API now covers are dropped: the API wins
            conn.execute("UPDATE accounts SET last_sync = ? WHERE alias = ?",
                         (datetime.now(timezone.utc).isoformat(timespec="seconds"), alias))
            conn.commit()
        except ApiError as exc:
            result.error = f"API error {exc.status}"
    report.expiring = expiring_consents(cfg, state)
    try:  # cosmetic: never fails the sync
        banks = {b for (b,) in conn.execute("SELECT DISTINCT bank FROM accounts")}
        report.logos_saved = logos.ensure(client, cfg.country, banks, cfg.data_dir / "logos",
                                          getattr(client, "_opener", None))
    except Exception:
        pass
    return report


@dataclass
class Diagnosis:
    alias: str
    asked_from: str
    error_status: int | None = None
    rows: int = 0
    span: str = "no dated row"
    statuses: dict = field(default_factory=dict)
    kept: int = 0
    without_ref: int = 0


def diagnose(cfg: Config, client, accounts: list[dict], since: str | None) -> list[Diagnosis]:
    """What the API returns, without storing anything or exposing any content."""
    start = since or (date.today() - timedelta(days=cfg.initial_history_days)).isoformat()
    out = []
    for acc in accounts:
        d = Diagnosis(acc["alias"], start)
        out.append(d)
        try:
            txs = client.transactions(acc["uid"], start)
        except ApiError as exc:
            d.error_status = exc.status
            continue
        d.rows = len(txs)
        d.statuses = dict(Counter(t.get("status") or "none" for t in txs))
        dates = sorted(x for x in (t.get("booking_date") or t.get("value_date") for t in txs) if x)
        if dates:
            d.span = f"{dates[0]} .. {dates[-1]}"
        d.kept = sum(1 for t in txs if store.normalize_transaction(t))
        d.without_ref = sum(1 for t in txs
                            if not (t.get("entry_reference") or t.get("transaction_id")))
    return out
