"""SQLite storage and CSV export.

Accounts are identified by a short alias only: no IBAN, no API identifier,
no counterparty account number is ever written here.
"""
from __future__ import annotations

import csv
import hashlib
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS transactions (
    account      TEXT    NOT NULL,
    tx_key       TEXT    NOT NULL,
    booking_date TEXT    NOT NULL,
    value_date   TEXT,
    amount_cents INTEGER NOT NULL,   -- signed: negative = debit
    currency     TEXT    NOT NULL,
    label        TEXT,
    counterparty TEXT,
    first_seen   TEXT    NOT NULL,
    PRIMARY KEY (account, tx_key)
);
CREATE TABLE IF NOT EXISTS balances (
    account        TEXT    NOT NULL,
    balance_type   TEXT    NOT NULL,
    reference_date TEXT    NOT NULL,
    amount_cents   INTEGER NOT NULL,
    currency       TEXT    NOT NULL,
    fetched_at     TEXT    NOT NULL,
    PRIMARY KEY (account, balance_type, reference_date)
);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def to_cents(amount: str | float | int) -> int:
    return int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def normalize_transaction(tx: dict) -> dict | None:
    """Map an API transaction to a storage row. Returns None to skip it.

    Pending transactions are skipped: their identifiers often change once
    booked, which would create duplicates.
    """
    status = tx.get("status")
    if status and status != "BOOK":
        return None
    amount = tx.get("transaction_amount") or {}
    booking = tx.get("booking_date") or tx.get("value_date") or tx.get("transaction_date")
    if "amount" not in amount or not booking:
        return None
    debit = tx.get("credit_debit_indicator") == "DBIT"
    cents = abs(to_cents(amount["amount"])) * (-1 if debit else 1)
    label = " ".join(tx.get("remittance_information") or []).strip()
    party = (tx.get("creditor") if debit else tx.get("debtor")) or {}
    return {
        "ref": tx.get("entry_reference") or tx.get("transaction_id"),
        "booking_date": booking,
        "value_date": tx.get("value_date"),
        "amount_cents": cents,
        "currency": amount.get("currency", ""),
        "label": label,
        "counterparty": party.get("name"),
    }


def _assign_keys(rows: list[dict]) -> list[dict]:
    """Stable key per row: the bank's reference, else a content hash plus an
    occurrence index so that two identical operations on the same day are kept."""
    seen: Counter = Counter()
    for row in rows:
        if row["ref"]:
            row["tx_key"] = "r:" + row["ref"]
            continue
        basis = "|".join(str(row[k]) for k in
                         ("booking_date", "amount_cents", "currency", "label", "counterparty"))
        digest = hashlib.sha256(basis.encode()).hexdigest()[:32]
        row["tx_key"] = f"h:{digest}#{seen[digest]}"
        seen[digest] += 1
    return rows


def insert_transactions(conn: sqlite3.Connection, account: str, raw: list[dict]) -> int:
    rows = _assign_keys([r for r in map(normalize_transaction, raw) if r])
    before = conn.total_changes
    now = _now()
    conn.executemany(
        """INSERT OR IGNORE INTO transactions
           (account, tx_key, booking_date, value_date, amount_cents, currency,
            label, counterparty, first_seen)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [(account, r["tx_key"], r["booking_date"], r["value_date"], r["amount_cents"],
          r["currency"], r["label"], r["counterparty"], now) for r in rows],
    )
    conn.commit()
    return conn.total_changes - before


def insert_balances(conn: sqlite3.Connection, account: str, raw: list[dict]) -> int:
    now = _now()
    today = now[:10]
    rows = []
    for b in raw:
        amount = b.get("balance_amount") or {}
        if "amount" not in amount:
            continue
        rows.append((account, b.get("balance_type") or "UNKNOWN",
                     b.get("reference_date") or today, to_cents(amount["amount"]),
                     amount.get("currency", ""), now))
    conn.executemany(
        """INSERT OR REPLACE INTO balances
           (account, balance_type, reference_date, amount_cents, currency, fetched_at)
           VALUES (?, ?, ?, ?, ?, ?)""", rows)
    conn.commit()
    return len(rows)


def last_booking_date(conn: sqlite3.Connection, account: str) -> str | None:
    row = conn.execute("SELECT MAX(booking_date) FROM transactions WHERE account = ?",
                       (account,)).fetchone()
    return row[0]


def rename_account(conn: sqlite3.Connection, old: str, new: str) -> None:
    for table in ("transactions", "balances"):
        conn.execute(f"UPDATE {table} SET account = ? WHERE account = ?", (new, old))
    conn.commit()


def export_csv(conn: sqlite3.Connection, out_dir: Path) -> list[Path]:
    """One CSV per account and year: <out_dir>/<alias>/<year>.csv (rewritten each time)."""
    written = []
    groups = conn.execute(
        "SELECT DISTINCT account, substr(booking_date, 1, 4) FROM transactions ORDER BY 1, 2"
    ).fetchall()
    for account, year in groups:
        path = out_dir / account / f"{year}.csv"
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        rows = conn.execute(
            """SELECT booking_date, label, amount_cents, currency, counterparty
               FROM transactions WHERE account = ? AND substr(booking_date, 1, 4) = ?
               ORDER BY booking_date, tx_key""", (account, year)).fetchall()
        with path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["date", "libelle", "montant", "sens", "devise", "contrepartie"])
            for date, label, cents, currency, party in rows:
                w.writerow([date, label, f"{abs(cents) / 100:.2f}",
                            "debit" if cents < 0 else "credit", currency, party or ""])
        written.append(path)
    return written
