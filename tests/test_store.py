"""Storage tests on fictitious data only."""
import csv
import tempfile
import unittest
from pathlib import Path

from bank_explorer import store


def tx(amount, indicator="DBIT", ref=None, day="2026-11-02", label="CB CAFE", status="BOOK"):
    t = {
        "transaction_amount": {"amount": amount, "currency": "EUR"},
        "credit_debit_indicator": indicator,
        "booking_date": day,
        "remittance_information": [label],
        "creditor": {"name": "Cafe Fictif", "iban": "FR00TEST"},
        "debtor": {"name": "Employeur Fictif"},
        "status": status,
    }
    if ref:
        t["entry_reference"] = ref
    return t


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.conn = store.connect(self.tmp / "t.db")

    def test_cents_rounding(self):
        self.assertEqual(store.to_cents("12.345"), 1235)
        self.assertEqual(store.to_cents("0.1"), 10)

    def test_sign_and_counterparty(self):
        debit = store.normalize_transaction(tx("4.50"))
        credit = store.normalize_transaction(tx("2000.00", "CRDT", label="SALAIRE"))
        self.assertEqual(debit["amount_cents"], -450)
        self.assertEqual(debit["counterparty"], "Cafe Fictif")
        self.assertEqual(credit["amount_cents"], 200000)
        self.assertEqual(credit["counterparty"], "Employeur Fictif")
        self.assertNotIn("iban", debit)

    def test_pending_skipped(self):
        self.assertIsNone(store.normalize_transaction(tx("1.00", status="PDNG")))

    def test_dedup_across_syncs(self):
        batch = [tx("4.50", ref="A1"), tx("9.90", ref="A2")]
        self.assertEqual(store.insert_transactions(self.conn, "bp", batch), 2)
        self.assertEqual(store.insert_transactions(self.conn, "bp", batch), 0)

    def test_identical_ops_without_ref_kept(self):
        batch = [tx("4.50"), tx("4.50")]
        self.assertEqual(store.insert_transactions(self.conn, "bp", batch), 2)
        self.assertEqual(store.insert_transactions(self.conn, "bp", batch), 0)

    def test_balances_and_last_date(self):
        n = store.insert_balances(self.conn, "bp", [
            {"balance_amount": {"amount": "100.00", "currency": "EUR"},
             "balance_type": "CLBD", "reference_date": "2026-11-27"}])
        self.assertEqual(n, 1)
        store.insert_transactions(self.conn, "bp", [tx("1", ref="X", day="2026-10-01"),
                                                    tx("1", ref="Y", day="2026-11-20")])
        self.assertEqual(store.last_booking_date(self.conn, "bp"), "2026-11-20")

    def test_rename_and_csv(self):
        store.insert_transactions(self.conn, "bp-1", [
            tx("4.50", ref="A", day="2025-12-31"),
            tx("2000", "CRDT", ref="B", day="2026-01-05", label="SALAIRE")])
        store.rename_account(self.conn, "bp-1", "bp-courant")
        paths = store.export_csv(self.conn, self.tmp / "csv")
        names = sorted(p.relative_to(self.tmp / "csv").as_posix() for p in paths)
        self.assertEqual(names, ["bp-courant/2025.csv", "bp-courant/2026.csv"])
        with (self.tmp / "csv/bp-courant/2026.csv").open() as fh:
            rows = list(csv.reader(fh))
        self.assertEqual(rows[0], ["date", "libelle", "montant", "sens", "devise", "contrepartie"])
        self.assertEqual(rows[1], ["2026-01-05", "SALAIRE", "2000.00", "credit", "EUR",
                                   "Employeur Fictif"])


if __name__ == "__main__":
    unittest.main()
