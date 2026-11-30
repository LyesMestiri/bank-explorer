"""Migration tests on fictitious data only."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from bank_explorer import store

LEGACY = """
CREATE TABLE transactions (
    account TEXT NOT NULL, tx_key TEXT NOT NULL, booking_date TEXT NOT NULL,
    value_date TEXT, amount_cents INTEGER NOT NULL, currency TEXT NOT NULL,
    label TEXT, counterparty TEXT, first_seen TEXT NOT NULL,
    PRIMARY KEY (account, tx_key));
CREATE TABLE balances (
    account TEXT NOT NULL, balance_type TEXT NOT NULL, reference_date TEXT NOT NULL,
    amount_cents INTEGER NOT NULL, currency TEXT NOT NULL, fetched_at TEXT NOT NULL,
    PRIMARY KEY (account, balance_type, reference_date));
INSERT INTO transactions VALUES
    ('demo', 'r:1', '2026-01-02', NULL, -500, 'EUR', 'CAFE FICTIF', NULL, '2026-01-03');
"""


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_fresh_database(self):
        conn = store.connect(self.tmp / "new.db")
        self.assertEqual(store.current_version(conn), store.latest_version())
        cols = {r[1] for r in conn.execute("PRAGMA table_info(transactions)")}
        self.assertTrue({"source", "import_id"} <= cols)
        self.assertEqual(store.migrate(conn), [])  # idempotent
        self.assertFalse(list(self.tmp.glob("*premigrate*")))  # nothing to back up

    def test_legacy_database_is_adopted_and_backed_up(self):
        path = self.tmp / "old.db"
        legacy = sqlite3.connect(path)
        legacy.executescript(LEGACY)
        legacy.close()

        conn = store.connect(path)
        row = conn.execute("SELECT label, source, import_id FROM transactions").fetchone()
        self.assertEqual(row, ("CAFE FICTIF", "api", None))
        backup = self.tmp / "old.db-premigrate-v0"
        self.assertTrue(backup.exists())
        self.assertEqual(oct(backup.stat().st_mode & 0o777), "0o600")
        cols = {r[1] for r in sqlite3.connect(backup).execute("PRAGMA table_info(transactions)")}
        self.assertNotIn("source", cols)  # backup is the pre-migration state

    def test_source_is_constrained(self):
        conn = store.connect(self.tmp / "c.db")
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO transactions (account, tx_key, booking_date, amount_cents,"
                         " currency, first_seen, source) VALUES ('a','k','2026-01-01',1,'EUR','x','csv')")

    def test_readonly_connection_cannot_write(self):
        store.connect(self.tmp / "r.db").close()
        ro = store.connect_readonly(self.tmp / "r.db")
        with self.assertRaises(sqlite3.OperationalError):
            ro.execute("DELETE FROM transactions")


if __name__ == "__main__":
    unittest.main()
