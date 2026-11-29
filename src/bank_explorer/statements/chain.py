"""Consistency between consecutive statements of one account.

Each statement's closing balance must be the next one's opening balance, and the
periods must follow each other. Findings contain dates only, never amounts.
"""
from __future__ import annotations

from .model import Statement


def check_chain(statements: list[Statement]) -> list[str]:
    ordered = sorted(statements, key=lambda s: (s.period_end, s.period_start))
    issues = []
    for a, b in zip(ordered, ordered[1:]):
        if (a.period_start, a.period_end) == (b.period_start, b.period_end):
            same = (a.opening_cents, a.closing_cents) == (b.opening_cents, b.closing_cents)
            issues.append(f"DUPLICATE period {a.period_start}..{a.period_end}"
                          f" ({'identical balances' if same else 'different balances'})")
        elif b.period_start < a.period_end:
            issues.append(f"OVERLAP {a.period_start}..{a.period_end} and "
                          f"{b.period_start}..{b.period_end}")
        elif b.period_start > a.period_end:
            issues.append(f"GAP between {a.period_end} and {b.period_start}")
        elif a.closing_cents != b.opening_cents:
            issues.append(f"BALANCE BREAK at {a.period_end}: closing differs from next opening")
    return issues
