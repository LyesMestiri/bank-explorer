"""Order statements into one continuous, duplicate-free timeline.

The proof of completeness is the chain of balances: a statement follows another when
its opening balance equals the other's closing balance. Each statement lists exactly
the operations that move the balance from its opening to its closing, so a chain of
equal balances imports every operation once, whatever the printed periods say. (When
the bank changed its statement cycle, some statements print a period longer than
what they actually cover, so period dates alone mislead; they are used only for
ordering and for reporting where a link is missing.)

Chains are extracted longest first. A chain that starts after the previous one ended
leaves a reported GAP; one that overlaps what is already covered and does not link
is set aside as UNRESOLVED; an exact copy of an accepted statement is REDUNDANT.
Reports contain dates only, never amounts.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .model import Statement, StatementOperation


@dataclass
class Piece:
    statement: Statement
    operations: list[StatementOperation]
    mode: str  # "start" | "full" (linked by balance) | "after-gap"


@dataclass
class Plan:
    pieces: list[Piece] = field(default_factory=list)
    redundant: list[Statement] = field(default_factory=list)   # exact copy of a kept statement
    unresolved: list[tuple[Statement, str]] = field(default_factory=list)
    gaps: list[tuple[str, str]] = field(default_factory=list)  # (covered until, next starts)


def _order(s: Statement) -> tuple:
    return (s.period_start, s.period_end)


def _longest_chain(nodes: list[Statement]) -> list[Statement]:
    """Longest run where each statement's opening equals the previous closing."""
    nodes = sorted(nodes, key=_order)
    best = [1] * len(nodes)
    prev = [-1] * len(nodes)
    for i, b in enumerate(nodes):
        for j in range(i):
            if nodes[j].closing_cents == b.opening_cents and best[j] + 1 > best[i]:
                best[i], prev[i] = best[j] + 1, j
    i = max(range(len(nodes)), key=lambda k: (best[k], -k))
    chain = []
    while i != -1:
        chain.append(nodes[i])
        i = prev[i]
    return chain[::-1]


def _same(a: Statement, b: Statement) -> bool:
    return (_order(a), a.opening_cents, a.closing_cents, len(a.operations)) == \
           (_order(b), b.opening_cents, b.closing_cents, len(b.operations))


def stitch(statements: list[Statement]) -> Plan:
    remaining = list(statements)
    segments: list[list[Statement]] = []
    while remaining:
        chain = _longest_chain(remaining)
        segments.append(chain)
        remaining = [s for s in remaining if not any(s is c for c in chain)]
    segments.sort(key=lambda seg: _order(seg[0]))

    plan = Plan()
    covered: str | None = None
    kept: list[Statement] = []
    for seg in segments:
        first = seg[0]
        if covered is not None and first.period_start < covered:
            for s in seg:
                if any(_same(s, k) for k in kept):
                    plan.redundant.append(s)
                else:
                    plan.unresolved.append((s, "overlaps imported statements and does not link "
                                               "to them by balance"))
            continue
        if covered is not None and first.period_start > covered:
            plan.gaps.append((covered, first.period_start))
        for k, s in enumerate(seg):
            mode = "start" if covered is None and k == 0 else \
                   "after-gap" if k == 0 else "full"
            plan.pieces.append(Piece(s, s.operations, mode))
            kept.append(s)
        covered = seg[-1].period_end
    return plan
