"""PDF import and API merge tests: synthetic statements and fictitious rows only."""
import io
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

from bank_explorer import cli, store
from bank_explorer.services import merge, statement_import as si

try:
    from tests.synthetic_statement import build
except ModuleNotFoundError:
    raise unittest.SkipTest("reportlab not installed")

JAN = [("05.02", "CARTE CAFE FICTIF", "05.02", -450, ["REF 0123456789012 FR7612345678901234567890123"]),
       ("10.02", "VIR SALAIRE EMPLOYEUR FICTIF", "10.02", 200000, [])]
FEB = [("05.03", "CARTE LIBRAIRIE IMAGINAIRE", "05.03", -1250, [])]


class ImportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.pdfs = self.tmp / "pdfs"
        self.pdfs.mkdir()
        build(self.pdfs / "a.pdf", JAN, 100000, period=((2026, 1, 21), (2026, 2, 21)))
        build(self.pdfs / "b.pdf", FEB, 100000 - 450 + 200000, period=((2026, 2, 21), (2026, 3, 21)))
        self.db = self.tmp / "data" / "bank-explorer.db"
        self.conn = store.connect(self.db)

    def do_import(self, account="bnp-test", dry_run=False, **kw):
        loaded, report = si.load([self.pdfs])
        return si.run(self.conn, account, loaded, report, bank="Banque Demo", name="Courant",
                      dry_run=dry_run, **kw)

    def rows(self, where=""):
        return self.conn.execute(f"SELECT booking_date, amount_cents, label, source, import_id "
                                 f"FROM transactions {where} ORDER BY booking_date").fetchall()

    def test_import_stores_rows_balances_and_account(self):
        r = self.do_import()
        self.assertEqual((r.statements_imported, r.operations_read, r.rejected), (2, 3, 0))
        rows = self.rows()
        self.assertEqual([(d, c) for d, c, *_ in rows],
                         [("2026-02-05", -450), ("2026-02-10", 200000), ("2026-03-05", -1250)])
        self.assertTrue(all(src == "pdf" and imp for *_, src, imp in rows))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0], 2)
        self.assertEqual(self.conn.execute("SELECT bank FROM accounts WHERE alias='bnp-test'").fetchone()[0],
                         "Banque Demo")
        closing = self.conn.execute("SELECT reference_date, amount_cents FROM balances "
                                    "ORDER BY reference_date DESC").fetchone()
        self.assertEqual(closing, ("2026-03-21", 100000 - 450 + 200000 - 1250))

    def test_idempotent(self):
        self.do_import()
        again = self.do_import()
        self.assertEqual((again.statements_imported, again.already_imported), (0, 2))
        self.assertEqual(len(self.rows()), 3)

    def test_adding_a_later_statement_imports_only_it(self):
        self.do_import()
        build(self.pdfs / "c.pdf", [], 100000 - 450 + 200000 - 1250,
              period=((2026, 3, 21), (2026, 4, 21)))
        r = self.do_import()
        self.assertEqual((r.statements_imported, r.already_imported), (1, 2))

    def test_dry_run_writes_nothing(self):
        r = self.do_import(dry_run=True)
        self.assertEqual(r.statements_imported, 2)
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 0)

    def test_counterparty_numbers_are_scrubbed(self):
        self.do_import()
        dump = " ".join(str(v) for row in self.conn.execute("SELECT label FROM transactions") for v in row)
        self.assertNotIn("FR7612345678901234567890123", dump)
        self.assertNotIn("0123456789012", dump)
        self.assertIn("[IBAN]", dump)
        self.assertIn("[REF]", dump)

    def test_identical_copy_is_skipped_by_hash(self):
        (self.pdfs / "copy.pdf").write_bytes((self.pdfs / "a.pdf").read_bytes())
        r = self.do_import()
        self.assertEqual((r.same_file, r.statements_imported), (1, 2))

    def test_unknown_account_needs_bank(self):
        loaded, report = si.load([self.pdfs])
        with self.assertRaises(ValueError):
            si.run(self.conn, "nope", loaded, report)

    def test_gap_is_reported(self):
        (self.pdfs / "b.pdf").unlink()
        build(self.pdfs / "d.pdf", [], 12345, period=((2026, 4, 21), (2026, 5, 21)))
        r = self.do_import()
        self.assertEqual(r.gaps, [("2026-02-21", "2026-04-21")])

    # --- merge with the API (API wins) ---------------------------------
    def api_row(self, key, day, cents, label="CARTE CAFE FICTIF"):
        self.conn.execute("INSERT INTO transactions (account, tx_key, booking_date, amount_cents, "
                          "currency, label, first_seen, source) VALUES ('bnp-test', ?, ?, ?, 'EUR', ?, 'x', 'api')",
                          (key, day, cents, label))

    def test_import_drops_rows_the_api_already_has(self):
        self.conn.execute("INSERT INTO accounts (alias, bank) VALUES ('bnp-test', 'B')")
        self.api_row("r:1", "2026-02-05", -450)                      # same day
        self.api_row("r:2", "2026-02-11", 200000, "VIR SALAIRE")     # one day later, shared word
        self.api_row("r:3", "2026-02-20", -999)                      # nothing to match
        r = self.do_import()
        self.assertEqual((r.merge.exact, r.merge.near, r.operations_kept), (1, 1, 1))
        self.assertEqual(sorted(src for *_, src, _ in self.rows()), ["api", "api", "api", "pdf"])
        self.assertEqual(r.merge.unmatched_in_api_range, 0)  # the remaining PDF row is after the API range

    def test_api_arriving_after_the_import_replaces_pdf_rows(self):
        self.do_import()
        self.api_row("r:1", "2026-02-05", -450)
        res = merge.merge_sources(self.conn, "bnp-test")
        self.assertEqual(res.exact, 1)
        self.assertEqual([src for *_, src, _ in self.rows("WHERE amount_cents = -450")], ["api"])

    def test_near_date_without_shared_label_word_is_not_merged(self):
        self.do_import()
        self.api_row("r:1", "2026-02-06", -450, "TOTALLY OTHER")
        res = merge.merge_sources(self.conn, "bnp-test")
        self.assertEqual((res.exact, res.near), (0, 0))
        self.assertEqual(len(self.rows("WHERE amount_cents = -450")), 2)

    def test_matching_is_one_to_one(self):
        self.do_import()
        # two PDF rows of the same amount and day, one API row: only one is merged
        self.conn.execute("INSERT INTO transactions (account, tx_key, booking_date, amount_cents, currency,"
                          " label, first_seen, source) VALUES ('bnp-test','p:dup','2026-02-05',-450,'EUR','CARTE CAFE','x','pdf')")
        self.api_row("r:1", "2026-02-05", -450)
        res = merge.merge_sources(self.conn, "bnp-test")
        self.assertEqual(res.exact, 1)
        self.assertEqual(len(self.rows("WHERE amount_cents = -450")), 2)  # one api + one pdf left

    # --- CLI ------------------------------------------------------------
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["statements", "import", str(self.pdfs), "--data-dir", str(self.tmp / "data"),
                             "--account", "bnp-cli", "--bank", "Banque Demo", *args])
        return code, out.getvalue() + err.getvalue()

    def test_cli_prints_counts_only(self):
        code, text = self.run_cli("--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("DRY RUN, nothing written.", text)
        self.assertIn("Statements: 2 imported", text)
        self.assertIn("Operations: 3 read", text)
        for leak in ("CAFE", "SALAIRE", "LIBRAIRIE", "2000,00", "1250"):
            self.assertNotIn(leak, text)
        code, text = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM transactions WHERE account='bnp-cli'").fetchone()[0], 3)


if __name__ == "__main__":
    unittest.main()
