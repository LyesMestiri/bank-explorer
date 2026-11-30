"""Data behind the charts: balance history, salaries, bank fees. Read-only.

Balance history is rebuilt from the operations and the known balances (API balances
and the closing balance of each imported statement): starting from the latest known
balance, each earlier day is that balance minus the operations booked since. When
the walk reaches an older known balance, the history restarts from it, so a missing
or misread operation only shifts the stretch up to the next known balance; the
difference is counted as a gap (never shown as an amount outside the chart).
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from .. import categories as cat
from . import viewer


@dataclass
class BalanceSeries:
    alias: str
    currency: str
    points: list[tuple[str, int]]  # (day, end-of-day balance in cents), ascending
    anchors: int = 0  # known balances used
    gaps: int = 0  # known balances that disagreed with the operations


def _anchors(conn: sqlite3.Connection, alias: str) -> list[tuple[str, int, str]]:
    """One known balance per day (closing booked first), newest first."""
    best: dict[str, tuple[int, str]] = {}
    for day, cents, cur, kind in conn.execute(
            """SELECT substr(reference_date, 1, 10), amount_cents, currency, balance_type
               FROM balances WHERE account = ?
               ORDER BY reference_date, (balance_type = 'CLBD')""", (alias,)):
        best[day] = (cents, cur)  # the last one written for a day wins: CLBD sorts last
    return sorted(((d, c, cur) for d, (c, cur) in best.items()), reverse=True)


def balance_series(conn: sqlite3.Connection, alias: str) -> BalanceSeries | None:
    """End-of-day balance from the first operation to today (None without any known balance)."""
    anchors = _anchors(conn, alias)
    if not anchors:
        return None
    moves: dict[str, int] = defaultdict(int)
    for day, cents in conn.execute(
            "SELECT booking_date, SUM(amount_cents) FROM transactions WHERE account = ? "
            "GROUP BY booking_date", (alias,)):
        moves[day[:10]] += cents
    known = {d: c for d, c, _ in anchors}
    latest_day, latest_cents, currency = anchors[0]
    first = min([*moves, *known])
    start = date.fromisoformat(first) - timedelta(days=1) if moves and min(moves) == first \
        else date.fromisoformat(first)
    end = max(date.today(), date.fromisoformat(max([*moves, latest_day])))

    series = BalanceSeries(alias, currency, [], anchors=len(anchors))
    # Forward from the latest known balance: operations booked after it.
    after = []
    bal = latest_cents
    d = date.fromisoformat(latest_day) + timedelta(days=1)
    while d <= end:
        bal += moves.get(d.isoformat(), 0)
        after.append((d.isoformat(), bal))
        d += timedelta(days=1)
    # Backward: balance at the end of day d-1 = balance at end of d minus d's operations.
    before = []
    bal = latest_cents
    d = date.fromisoformat(latest_day)
    while d >= start:
        iso = d.isoformat()
        if iso in known and iso != latest_day:
            if known[iso] != bal:
                series.gaps += 1
            bal = known[iso]
        before.append((iso, bal))
        bal -= moves.get(iso, 0)
        d -= timedelta(days=1)
    series.points = before[::-1] + after
    return series


PERIODS = {"3m": 92, "1y": 366, "2y": 731, "5y": 1827, "all": None}


def clip(points: list[tuple[str, int]], period: str, today: date | None = None):
    days = PERIODS.get(period)
    if days is None:
        return points
    since = ((today or date.today()) - timedelta(days=days)).isoformat()
    return [p for p in points if p[0] >= since]


def thin(points: list[tuple[str, int]], max_days: int = 760) -> list[tuple[str, int]]:
    """Daily points up to about two years; beyond, the last day of each week (and the
    very last point), which keeps every month's level while staying light to draw."""
    if len(points) <= max_days:
        return points
    out = [p for p in points if date.fromisoformat(p[0]).weekday() == 6]
    if not out or out[-1] != points[-1]:
        out.append(points[-1])
    if out[0] != points[0]:
        out.insert(0, points[0])
    return out


def total_series(series: list[BalanceSeries]) -> list[tuple[str, int]]:
    """Sum of several balance series (same currency), day by day; an account counts 0
    before its first day and keeps its last value after."""
    days = sorted({d for s in series for d, _ in s.points})
    lookup = [dict(s.points) for s in series]
    last = [0] * len(series)
    out = []
    for d in days:
        for i, values in enumerate(lookup):
            if d in values:
                last[i] = values[d]
        out.append((d, sum(last)))
    return out


# --- salaries and fees ---------------------------------------------------------------

@dataclass
class Item:
    account: str
    date: str
    label: str
    currency: str
    amount_cents: int  # the operation's signed amount
    value_cents: int  # what counts on the chart: the pay, or the fee charged
    series: str
    month: str  # YYYY-MM the value is attributed to
    rule: int


@dataclass
class Breakdown:
    category: str
    series: list[str]  # in rule order: the colour follows the series, never its rank
    items: list[Item]
    monthly: dict[str, dict[str, dict[str, int]]] = field(default_factory=dict)  # cur->month->series->cents
    yearly: dict[str, dict[str, dict[str, int]]] = field(default_factory=dict)
    duplicates_skipped: int = 0

    def currencies(self) -> list[str]:
        return sorted(self.monthly, key=lambda c: (c != "EUR", c))


def breakdown(conn: sqlite3.Connection, rules: list[cat.Rule], category: str) -> Breakdown:
    """Operations of one category (salaire or frais) and their totals per month and year.
    Probable duplicates (a card account echoing another account's debit) are left out,
    so nothing is counted twice."""
    series = list(dict.fromkeys(r.series for r in rules if r.category == category))
    out = Breakdown(category, series, [])
    if not series:
        return out
    dups = viewer.probable_card_debits(conn)
    for acc, key, day, label, party, cents, currency in conn.execute(
            """SELECT account, tx_key, booking_date, COALESCE(label, ''), COALESCE(counterparty, ''),
                      amount_cents, currency FROM transactions ORDER BY booking_date, account, tx_key"""):
        text = cat.normalise(label, party)
        rule = cat.classify(rules, acc, text, cents)
        if rule is None or rule.category != category:
            continue
        if (acc, key) in dups:
            out.duplicates_skipped += 1
            continue
        if category == "salaire":
            value, month = cents, cat.pay_month(rule, day, text)
        else:
            value, month = cat.fee_cents(rule, text, cents), day[:7]
        out.items.append(Item(acc, day[:10], text, currency, cents, value, rule.series, month,
                              rule.index))
    for it in out.items:
        m = out.monthly.setdefault(it.currency, {}).setdefault(it.month, {})
        m[it.series] = m.get(it.series, 0) + it.value_cents
        y = out.yearly.setdefault(it.currency, {}).setdefault(it.month[:4], {})
        y[it.series] = y.get(it.series, 0) + it.value_cents
    return out


def month_range(first: str, last: str) -> list[str]:
    y, m = int(first[:4]), int(first[5:7])
    out = []
    while f"{y:04d}-{m:02d}" <= last:
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def rule_counts(conn: sqlite3.Connection, rules: list[cat.Rule]) -> list[dict]:
    """Per rule: number of operations it takes and the years they span. Counts only."""
    stats = {r.index: {"rule": r.index, "category": r.category, "series": r.series,
                       "operations": 0, "first": None, "last": None} for r in rules}
    for acc, day, label, party, cents in conn.execute(
            "SELECT account, booking_date, COALESCE(label, ''), COALESCE(counterparty, ''), "
            "amount_cents FROM transactions"):
        rule = cat.classify(rules, acc, cat.normalise(label, party), cents)
        if rule is None:
            continue
        s = stats[rule.index]
        s["operations"] += 1
        s["first"] = min(s["first"] or day[:4], day[:4])
        s["last"] = max(s["last"] or day[:4], day[:4])
    return list(stats.values())
