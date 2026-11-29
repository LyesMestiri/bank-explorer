"""Statement model and the reconciliation gate (no I/O).

Error messages never contain amounts, labels or identifiers.
"""
from __future__ import annotations

from dataclasses import dataclass, field


class StatementError(Exception):
    """The file is not a statement this parser understands."""


class ReconciliationError(StatementError):
    """The numbers do not add up: the statement is rejected, nothing is imported."""


@dataclass
class StatementOperation:
    date: str                 # ISO, year inferred from the statement period
    value_date: str | None    # ISO
    label: str                # first line
    details: list[str]        # indented lines below the operation
    amount_cents: int | None  # signed: negative = debit (None only while parsing)


@dataclass
class Statement:
    kind: str                 # "chq" | "ldd" | "lva"
    period_start: str         # ISO
    period_end: str           # ISO
    opening_cents: int        # signed: negative = overdrawn
    closing_cents: int
    declared_debit_cents: int
    declared_credit_cents: int
    operations: list[StatementOperation] = field(default_factory=list)


def reconcile(st: Statement) -> None:
    """opening + credits - debits must equal closing, and the sums must match
    the totals printed on the statement. This is what proves no line was misread."""
    debits = -sum(o.amount_cents for o in st.operations if o.amount_cents < 0)
    credits = sum(o.amount_cents for o in st.operations if o.amount_cents > 0)
    if debits != st.declared_debit_cents:
        raise ReconciliationError("sum of debits differs from the printed total")
    if credits != st.declared_credit_cents:
        raise ReconciliationError("sum of credits differs from the printed total")
    if st.opening_cents + credits - debits != st.closing_cents:
        raise ReconciliationError("opening balance + operations does not give the closing balance")
