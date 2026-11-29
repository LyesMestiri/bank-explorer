"""Read-only queries for the viewer. Takes a connection, never writes."""
from __future__ import annotations

import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

CARD_ACCOUNT = re.compile(r"(?i)carte|visa|card")  # product name of a card account
DEBIT_DELAY_DAYS = 10  # a deferred card debit lands within this many days after month end


@dataclass
class AccountSummary:
    alias: str
    bank: str
    name: str
    currency: str
    iban_masked: str
    consent_until: str | None
    last_sync: str | None
    balance_cents: int | None
    n_operations: int
    balance_date: str | None = None
    balance_currency: str | None = None

    @property
    def unit(self) -> str:
        """Currency of the figure shown: the balance's own, else the account's. Some
        banks declare an account with "XXX" (no currency) yet return EUR balances."""
        return self.balance_currency or self.currency

    def stale(self, before: str) -> bool:
        """Recently synced accounts are current whatever reference date the bank gives;
        otherwise (statement-only accounts) the balance date decides."""
        if self.last_sync and self.last_sync[:10] >= before:
            return False
        return bool(self.balance_date) and self.balance_date < before


def accounts(conn: sqlite3.Connection) -> list[AccountSummary]:
    rows = conn.execute(
        """SELECT a.alias, a.bank, a.name, a.currency, a.iban_masked, a.consent_until,
                  a.last_sync,
                  (SELECT b.amount_cents FROM balances b WHERE b.account = a.alias
                   ORDER BY b.reference_date DESC, (b.balance_type = 'CLBD') DESC LIMIT 1),
                  (SELECT COUNT(*) FROM transactions t WHERE t.account = a.alias),
                  (SELECT b.reference_date FROM balances b WHERE b.account = a.alias
                   ORDER BY b.reference_date DESC, (b.balance_type = 'CLBD') DESC LIMIT 1),
                  (SELECT b.currency FROM balances b WHERE b.account = a.alias
                   ORDER BY b.reference_date DESC, (b.balance_type = 'CLBD') DESC LIMIT 1)
           FROM accounts a ORDER BY a.bank, a.alias""").fetchall()
    return [AccountSummary(*r) for r in rows]


STALE_DAYS = 7  # a balance older than this is shown as such


@dataclass
class BankGroup:
    bank: str
    accounts: list[AccountSummary]
    totals: dict[str, int]  # currency -> cents (latest balance of each account)


@dataclass
class Dashboard:
    banks: list[BankGroup]
    totals: dict[str, int]  # currency -> cents, all banks
    main_currency: str
    oldest_balance: str | None


def dashboard(conn: sqlite3.Connection, main_currency: str = "EUR") -> Dashboard:
    """Accounts grouped by bank with the sum of their latest balances, per currency.
    Currencies are never converted (that would need a third-party rate source)."""
    groups: dict[str, BankGroup] = {}
    totals: dict[str, int] = {}
    for a in accounts(conn):
        g = groups.setdefault(a.bank, BankGroup(a.bank, [], {}))
        g.accounts.append(a)
        if a.balance_cents is not None:
            g.totals[a.unit] = g.totals.get(a.unit, 0) + a.balance_cents
            totals[a.unit] = totals.get(a.unit, 0) + a.balance_cents
    banks = sorted(groups.values(), key=lambda g: (-g.totals.get(main_currency, 0), g.bank))
    for g in banks:
        g.accounts.sort(key=lambda a: (a.unit != main_currency, -(a.balance_cents or 0), a.alias))
    dates = [a.balance_date for g in banks for a in g.accounts if a.balance_date]
    return Dashboard(banks, totals, main_currency, min(dates) if dates else None)


def probable_card_debits(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    """Rows that probably repeat an operation of another account (two rules, see below).

    Rule 2: a card account (its product name says so) lists a row for which another
    account of the same bank has a twin (same day, amount and currency): the card row
    is an echo of that debit and is flagged; the debit on the other account stays.
    Matching is one-to-one.

    Rule 1:
    A deferred-debit card account lists each purchase, then the current account
    shows one debit for the month's total. A debit is flagged when its amount
    equals the sum of at least two operations of another account (same
    currency) over one calendar month, and it is booked within a few days after
    that month. This is a heuristic: flagged rows are shown, never deleted.
    """
    sums: dict[tuple[str, int], list[tuple[str, str]]] = defaultdict(list)
    for acc, month, cur, total, n in conn.execute(
            """SELECT account, substr(booking_date, 1, 7), currency, SUM(amount_cents), COUNT(*)
               FROM transactions GROUP BY 1, 2, 3"""):
        if n >= 2 and total < 0:
            sums[(cur, total)].append((acc, month))
    flagged = _card_echoes(conn)
    for acc, key, day, cur, cents in conn.execute(
            "SELECT account, tx_key, booking_date, currency, amount_cents FROM transactions "
            "WHERE amount_cents < 0"):
        for other, month in sums.get((cur, cents), ()):
            if other == acc:
                continue
            y, m = int(month[:4]), int(month[5:])
            end = date(y + m // 12, m % 12 + 1, 1) - timedelta(days=1)
            if end < date.fromisoformat(day) <= end + timedelta(days=DEBIT_DELAY_DAYS):
                flagged.add((acc, key))
                break
    return flagged


def _card_echoes(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    bank = {}
    cards = set()
    for alias, b, name in conn.execute("SELECT alias, bank, name FROM accounts"):
        bank[alias] = b
        if CARD_ACCOUNT.search(name or ""):
            cards.add(alias)
    if not cards:
        return set()
    twins: Counter = Counter()
    card_rows = []
    for acc, key, day, cents, cur in conn.execute(
            "SELECT account, tx_key, booking_date, amount_cents, currency FROM transactions "
            "ORDER BY booking_date, tx_key"):
        if acc in cards:
            card_rows.append((acc, key, (bank.get(acc), day, cents, cur)))
        elif acc in bank:
            twins[(bank[acc], day, cents, cur)] += 1
    flagged = set()
    for acc, key, k in card_rows:
        if twins[k] > 0:
            twins[k] -= 1
            flagged.add((acc, key))
    return flagged


@dataclass
class Operation:
    account: str
    date: str
    label: str
    counterparty: str
    amount_cents: int
    currency: str
    probable_duplicate: bool
    source: str = "api"


def operations(conn: sqlite3.Connection, account: str | None = None, page: int = 1,
               per_page: int = 50, hide_duplicates: bool = False
               ) -> tuple[list[Operation], bool]:
    """One page of operations, newest first; the bool says whether more follow."""
    dups = probable_card_debits(conn)
    where, args = ("WHERE account = ?", [account]) if account else ("", [])
    cur = conn.execute(
        f"""SELECT account, tx_key, booking_date, COALESCE(label, ''), COALESCE(counterparty, ''),
                   amount_cents, currency, source FROM transactions {where}
            ORDER BY booking_date DESC, account, tx_key""", args)
    skip = (page - 1) * per_page
    out: list[Operation] = []
    seen = 0
    has_more = False
    for acc, key, day, label, party, cents, currency, source in cur:
        is_dup = (acc, key) in dups
        if hide_duplicates and is_dup:
            continue
        seen += 1
        if seen <= skip:
            continue
        if len(out) == per_page:
            has_more = True
            break
        out.append(Operation(acc, day, label, party, cents, currency, is_dup, source))
    return out, has_more


def account_exists(conn: sqlite3.Connection, alias: str) -> bool:
    return conn.execute("SELECT 1 FROM accounts WHERE alias = ?", (alias,)).fetchone() is not None
