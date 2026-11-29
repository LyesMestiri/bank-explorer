import tempfile
import unittest
from datetime import date
from pathlib import Path

from bank_explorer import cli, store
from bank_explorer.services import demo


class DemoTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp()) / "demo"

    def test_generates_and_is_deterministic(self):
        a = demo.generate(self.dir, today=date(2026, 11, 29))
        b = demo.generate(self.dir, today=date(2026, 11, 29))  # regenerates in place
        self.assertEqual(a, b)
        self.assertEqual(set(a), {"demo-courant", "demo-carte", "demo-epargne", "demo-voyage"})
        conn = store.connect(self.dir / "bank-explorer.db")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0],
                         sum(a.values()))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 4)

    def test_deferred_debit_matches_card_month(self):
        demo.generate(self.dir, today=date(2026, 11, 29))
        conn = store.connect(self.dir / "bank-explorer.db")
        month, total = conn.execute(
            "SELECT substr(booking_date,1,7), SUM(amount_cents) FROM transactions "
            "WHERE account='demo-carte' AND booking_date < '2026-10-01' "
            "GROUP BY 1 ORDER BY 1 DESC LIMIT 1").fetchone()
        debit = conn.execute(
            "SELECT amount_cents FROM transactions WHERE account='demo-courant' "
            "AND label='DEBIT MENSUEL CARTE' AND booking_date LIKE '2026-10-%'").fetchone()[0]
        self.assertEqual((month, debit), ("2026-09", total))

    def test_refuses_non_demo_directory(self):
        self.dir.mkdir()
        (self.dir / "bank-explorer.db").write_text("real data stand-in")
        with self.assertRaises(demo.NotADemoDirectory):
            demo.generate(self.dir)
        self.assertEqual((self.dir / "bank-explorer.db").read_text(), "real data stand-in")

    def test_cli_needs_no_config(self):
        code = cli.main(["--config", "/nonexistent/config.toml", "demo",
                         "--data-dir", str(self.dir)])
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
