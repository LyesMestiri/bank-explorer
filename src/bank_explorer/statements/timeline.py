"""Build one continuous, duplicate-free timeline from overlapping statements.

When the bank changed its statement cycle, some periods overlap or leave a gap.
Rule: keep the statement that reaches furthest from the date already covered; from
an overlapping one take only the operations not already imported (same date, amount
and label), falling back to "dated after the covered date" when matching does not
reconcile. It is accepted only if (balance reached + those operations) equals its
printed closing balance. Anything that does not add up is set aside and reported,
never imported. (The printed date is the operation date, while the next statement
orders by booking date, so a date cut alone can misplace operations at the border.)
Reports contain dates only, never amounts.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from .model import Statement, StatementOperation


@dataclass
class Piece:
    statement: Statement
    operations: list[StatementOperation]
    mode: str  # "start" | "full" | "tail" | "after-gap"


@dataclass
class Plan:
    pieces: list[Piece] = field(default_factory=list)
    redundant: list[Statement] = field(default_factory=list)   # fully covered already
    unresolved: list[tuple[Statement, str]] = field(default_factory=list)
    gaps: list[tuple[str, str]] = field(default_factory=list)  # (covered until, next starts)


def _key(o: StatementOperation) -> tuple:
    return (o.date, o.amount_cents, o.label)


def _new_operations(pick: Statement, known: Counter, covered: str) -> list[list[StatementOperation]]:
    """Candidate sets of new operations for an overlapping statement, best first."""
    left = Counter(known)
    unmatched = []
    for o in pick.operations:
        if left[_key(o)] > 0:
            left[_key(o)] -= 1
        else:
            unmatched.append(o)
    by_date = [o for o in pick.operations if o.date > covered]
    return [unmatched, by_date]


def stitch(statements: list[Statement]) -> Plan:
    known: Counter = Counter()  # operations already imported
    remaining = sorted(statements, key=lambda s: (s.period_start, s.period_end))
    plan = Plan()
    covered: str | None = None   # last date covered
    balance: int | None = None   # balance at that date
    while remaining:
        if covered is not None:
            for s in [s for s in remaining if s.period_end <= covered]:
                plan.redundant.append(s)
                remaining.remove(s)
            if not remaining:
                break
        usable = [] if covered is None else [s for s in remaining if s.period_start <= covered]
        gap = covered is not None and not usable
        if covered is None or gap:  # start of the timeline, or a hole: restart at the earliest
            first = min(s.period_start for s in remaining)
            usable = [s for s in remaining if s.period_start == first]
            if gap:
                plan.gaps.append((covered, first))
        pick = max(usable, key=lambda s: s.period_end)
        remaining.remove(pick)

        if covered is None:
            plan.pieces.append(Piece(pick, pick.operations, "start"))
            known.update(map(_key, pick.operations))
        elif gap:
            plan.pieces.append(Piece(pick, pick.operations, "after-gap"))
            known.update(map(_key, pick.operations))
        elif pick.period_start == covered:
            if pick.opening_cents != balance:
                plan.unresolved.append((pick, "opening balance differs from the balance reached"))
                continue
            plan.pieces.append(Piece(pick, pick.operations, "full"))
            known.update(map(_key, pick.operations))
        else:
            candidates = _new_operations(pick, known, covered)
            chosen = next((c for c in candidates
                           if balance + sum(o.amount_cents for o in c) == pick.closing_cents), None)
            if chosen is None:
                ending_here = [s for s in statements if s.period_end == pick.period_start]
                link = ("no statement ends where it starts" if not ending_here else
                        "its opening matches the closing of the statement ending where it starts"
                        if any(s.closing_cents == pick.opening_cents for s in ending_here) else
                        "its opening differs from the closing of the statement ending where it starts")
                dates = sorted(o.date for o in pick.operations)
                known_in_overlap = sum(n for k, n in known.items() if k[0] >= pick.period_start)
                by_amount = Counter((k[0], k[1]) for k in known.elements())
                loose = sum(1 for o in pick.operations if by_amount[(o.date, o.amount_cents)] > 0)
                plan.unresolved.append((pick, (
                    f"overlap does not reconcile with the balance reached "
                    f"({len(candidates[0])} new of {len(pick.operations)} operations; {link}; "
                    f"operations dated {dates[0] if dates else '-'}..{dates[-1] if dates else '-'}, "
                    f"{sum(1 for d in dates if d <= covered)} dated up to {covered}; "
                    f"{known_in_overlap} already-imported operations dated from {pick.period_start}; "
                    f"{loose} match on date and amount only)")))
                continue
            plan.pieces.append(Piece(pick, chosen, "tail"))
            known.update(map(_key, chosen))
        covered, balance = pick.period_end, pick.closing_cents
    return plan
