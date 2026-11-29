"""Build one continuous, duplicate-free timeline from overlapping statements.

When the bank changed its statement cycle, some periods overlap or leave a gap.
Rule: keep the statement that reaches furthest from the date already covered; from
an overlapping one take only the operations dated after that date, and accept it
only if (balance reached + those operations) equals its printed closing balance.
Anything that does not add up is set aside and reported, never imported.
Reports contain dates only, never amounts.
"""
from __future__ import annotations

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


def stitch(statements: list[Statement]) -> Plan:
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
        elif gap:
            plan.pieces.append(Piece(pick, pick.operations, "after-gap"))
        elif pick.period_start == covered:
            if pick.opening_cents != balance:
                plan.unresolved.append((pick, "opening balance differs from the balance reached"))
                continue
            plan.pieces.append(Piece(pick, pick.operations, "full"))
        else:
            tail = [o for o in pick.operations if o.date > covered]
            if balance + sum(o.amount_cents for o in tail) != pick.closing_cents:
                plan.unresolved.append((pick, "overlap does not reconcile with the balance reached"))
                continue
            plan.pieces.append(Piece(pick, tail, "tail"))
        covered, balance = pick.period_end, pick.closing_cents
    return plan
