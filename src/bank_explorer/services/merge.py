"""Merge PDF-statement rows with API rows. API rows win.

The two sources share no identifier, so a PDF row is considered the same operation as
an API row when the amount is equal and the date is the same, or within a few days
with a label word in common (the statement prints the operation date, the API the
booking date). Matching is one-to-one. Matched PDF rows are deleted.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta

NEAR_DAYS = 3


@dataclass
class MergeResult:
    exact: int = 0
    near: int = 0
    unmatched_in_api_range: int = 0  # PDF rows inside the API's date range with no API twin


def _words(text: str) -> set[str]:
    return set(re.findall(r"[A-Z0-9]{4,}", text.upper()))


def merge_sources(conn: sqlite3.Connection, account: str) -> MergeResult:
    """Does not commit: the caller decides (commit, or rollback for a dry run)."""
    result = MergeResult()
    api = conn.execute(
        """SELECT tx_key, booking_date, amount_cents, COALESCE(label, '') || ' ' ||
                  COALESCE(counterparty, '') FROM transactions
           WHERE account = ? AND source = 'api'""", (account,)).fetchall()
    if not api:
        return result
    lo = min(r[1] for r in api)
    hi = max(r[1] for r in api)
    margin = timedelta(days=NEAR_DAYS)
    pdf = conn.execute(
        """SELECT tx_key, booking_date, amount_cents, COALESCE(label, '') FROM transactions
           WHERE account = ? AND source = 'pdf' AND booking_date BETWEEN ? AND ?
           ORDER BY booking_date, tx_key""",
        (account, (date.fromisoformat(lo) - margin).isoformat(),
         (date.fromisoformat(hi) + margin).isoformat())).fetchall()

    free: dict[tuple, list] = {}
    for key, day, cents, text in api:
        free.setdefault((day, cents), []).append((key, day, cents, text))
    api_by_amount: dict[int, list] = {}
    matched: list[str] = []
    rest = []
    for row in pdf:  # pass 1: same date, same amount
        bucket = free.get((row[1], row[2]))
        if bucket:
            bucket.pop()
            matched.append(row[0])
            result.exact += 1
        else:
            rest.append(row)
    for bucket in free.values():
        for item in bucket:
            api_by_amount.setdefault(item[2], []).append(item)
    for key, day, cents, label in rest:  # pass 2: close date, shared label word
        d = date.fromisoformat(day)
        best = None
        for cand in api_by_amount.get(cents, []):
            gap = abs((date.fromisoformat(cand[1]) - d).days)
            if gap <= NEAR_DAYS and _words(label) & _words(cand[3]) and (best is None or gap < best[0]):
                best = (gap, cand)
        if best:
            api_by_amount[cents].remove(best[1])
            matched.append(key)
            result.near += 1
        elif lo <= day <= hi:
            result.unmatched_in_api_range += 1
    conn.executemany("DELETE FROM transactions WHERE account = ? AND tx_key = ?",
                     [(account, k) for k in matched])
    return result
