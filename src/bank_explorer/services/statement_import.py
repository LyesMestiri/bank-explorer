"""Import PDF bank statements into the database.

Idempotent by file hash. Statements are ordered by balance continuity (see
statements.timeline); operations are stored with source = 'pdf'. Counterparty account
numbers and long references printed in the statement's detail lines are scrubbed
before storage. After the import, rows that duplicate API rows are merged away
(the API wins). Nothing here prints: callers report counts and dates only.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from ..statements import bnp
from ..statements.model import Statement, StatementError
from ..statements.timeline import stitch
from .merge import MergeResult, merge_sources

IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b")
LONG_DIGITS = re.compile(r"\d{9,}")


def scrub(text: str) -> str:
    """Remove account numbers and long references from a statement line."""
    return LONG_DIGITS.sub("[REF]", IBAN.sub("[IBAN]", text))


@dataclass
class Loaded:
    file_hash: str
    statement: Statement


@dataclass
class ImportReport:
    files: int = 0
    rejected: int = 0
    same_file: int = 0           # same bytes seen twice
    already_imported: int = 0
    redundant: int = 0
    unresolved: list = field(default_factory=list)   # (period_start, period_end, reason)
    gaps: list = field(default_factory=list)         # (from, to)
    statements_imported: int = 0
    operations_read: int = 0
    merge: MergeResult = field(default_factory=MergeResult)

    @property
    def operations_kept(self) -> int:
        return self.operations_read - self.merge.exact - self.merge.near


def load(paths: list[Path]) -> tuple[list[Loaded], ImportReport]:
    report = ImportReport()
    files: list[Path] = []
    for p in paths:
        files += sorted(p.rglob("*.pdf")) if p.is_dir() else [p]
    report.files = len(files)
    seen: set[str] = set()
    loaded = []
    for f in files:
        digest = hashlib.sha256(f.read_bytes()).hexdigest()
        if digest in seen:
            report.same_file += 1
            continue
        seen.add(digest)
        try:
            loaded.append(Loaded(digest, bnp.parse(f)))
        except StatementError:
            report.rejected += 1
    return loaded, report


def _ensure_account(conn: sqlite3.Connection, alias: str, bank: str | None, name: str | None) -> None:
    if conn.execute("SELECT 1 FROM accounts WHERE alias = ?", (alias,)).fetchone():
        return
    if not bank:
        raise ValueError("unknown account: give --bank (and --name) to create it")
    conn.execute("INSERT INTO accounts (alias, bank, name, currency, iban_masked) "
                 "VALUES (?, ?, ?, 'EUR', '-')", (alias, bank, name or ""))


def run(conn: sqlite3.Connection, alias: str, loaded: list[Loaded], report: ImportReport,
        bank: str | None = None, name: str | None = None, dry_run: bool = False) -> ImportReport:
    """Writes inside one transaction: committed unless dry_run (then rolled back)."""
    try:
        _ensure_account(conn, alias, bank, name)
        plan = stitch([item.statement for item in loaded])
        by_statement = {id(item.statement): item for item in loaded}
        known = {h for (h,) in conn.execute("SELECT file_hash FROM imports")}
        report.redundant = len(plan.redundant)
        report.gaps = list(plan.gaps)
        report.unresolved = [(s.period_start, s.period_end, why) for s, why in plan.unresolved]
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for piece in plan.pieces:
            item = by_statement[id(piece.statement)]
            if item.file_hash in known:
                report.already_imported += 1
                continue
            st = piece.statement
            cur = conn.execute(
                """INSERT INTO imports (file_hash, account, period_start, period_end,
                                        n_operations, imported_at) VALUES (?, ?, ?, ?, ?, ?)""",
                (item.file_hash, alias, st.period_start, st.period_end, len(st.operations), now))
            import_id = cur.lastrowid
            conn.executemany(
                """INSERT INTO transactions (account, tx_key, booking_date, value_date,
                       amount_cents, currency, label, counterparty, first_seen, source, import_id)
                   VALUES (?, ?, ?, ?, ?, 'EUR', ?, NULL, ?, 'pdf', ?)""",
                [(alias, f"p:{item.file_hash[:16]}:{i}", o.date, o.value_date, o.amount_cents,
                  scrub(" | ".join([o.label, *o.details]))[:300], now, import_id)
                 for i, o in enumerate(st.operations)])
            conn.execute(
                """INSERT OR IGNORE INTO balances (account, balance_type, reference_date,
                       amount_cents, currency, fetched_at) VALUES (?, 'CLBD', ?, ?, 'EUR', ?)""",
                (alias, st.period_end, st.closing_cents, now))
            report.statements_imported += 1
            report.operations_read += len(st.operations)
        report.merge = merge_sources(conn, alias)
    except Exception:
        conn.rollback()
        raise
    if dry_run:
        conn.rollback()
    else:
        conn.commit()
    return report
