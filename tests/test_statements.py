"""Statement parser tests, on synthetic PDFs only."""
import io
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

from bank_explorer import cli
from bank_explorer.statements.model import ReconciliationError, StatementError

try:
    from bank_explorer.statements import bnp
    from tests.synthetic_statement import build
except ModuleNotFoundError:  # minimal install: no PDF extra, no test PDF writer
    raise unittest.SkipTest("pdf extra or reportlab not installed")

OPS = [
    ("23.12", "CARTE CAFE FICTIF", "22.12", -450, []),
    ("02.01", "VIR SALAIRE EMPLOYEUR FICTIF", "02.01", 200000, ["REF 0000TEST"]),
    ("05.01", "PRLV LOYER AGENCE EXEMPLE", "05.01", -72000, ["ECHEANCE JANVIER", "MANDAT 000"]),
    ("15.01", "VIR RECU AMI FICTIF", "14.01", 12050, []),
]


class ParserTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def pdf(self, **kw):
        return build(self.tmp / "s.pdf", kw.pop("ops", OPS), kw.pop("opening", 150000), **kw)

    def test_round_trip(self):
        st = bnp.parse(self.pdf())
        self.assertEqual((st.kind, st.period_start, st.period_end),
                         ("chq", "2025-12-21", "2026-01-21"))
        self.assertEqual(st.opening_cents, 150000)
        self.assertEqual(st.closing_cents, 150000 - 450 + 200000 - 72000 + 12050)
        self.assertEqual([(o.date, o.amount_cents) for o in st.operations],
                         [("2025-12-23", -450), ("2026-01-02", 200000),
                          ("2026-01-05", -72000), ("2026-01-15", 12050)])
        self.assertEqual(st.operations[0].value_date, "2025-12-22")  # year inferred
        self.assertEqual(st.operations[2].label, "PRLV LOYER AGENCE EXEMPLE")
        self.assertEqual(st.operations[2].details, ["ECHEANCE JANVIER", "MANDAT 000"])

    def test_multi_page(self):
        many = [(f"{d:02d}.01", f"CARTE SHOP {d}", f"{d:02d}.01", -100 * d, []) for d in range(1, 21)]
        st = bnp.parse(self.pdf(ops=many, per_page=7))
        self.assertEqual(len(st.operations), 20)
        self.assertEqual(sum(o.amount_cents for o in st.operations), -100 * sum(range(1, 21)))

    def test_overdrawn_opening_and_closing(self):
        st = bnp.parse(self.pdf(opening=-5000))
        self.assertEqual(st.opening_cents, -5000)
        self.assertEqual(st.closing_cents, -5000 - 450 + 200000 - 72000 + 12050)
        neg = bnp.parse(self.pdf(opening=-5000, ops=[("10.01", "CARTE X", "10.01", -300, [])]))
        self.assertEqual(neg.closing_cents, -5300)  # closing printed as DEBITEUR

    def test_other_kinds_and_long_period(self):
        for kind in ("ldd", "lva"):
            st = bnp.parse(self.pdf(kind=kind, period=((2025, 7, 21), (2026, 1, 21)),
                                    ops=[("21.07", "INTERETS", "21.07", 1500, []),
                                         ("03.01", "VIR", "03.01", 20000, [])]))
            self.assertEqual(st.kind, kind)

    def test_year_boundary_dates(self):
        st = bnp.parse(self.pdf(ops=[("31.12", "CARTE A", "31.12", -100, []),
                                     ("02.01", "CARTE B", "01.01", -200, [])]))
        self.assertEqual([o.date for o in st.operations], ["2025-12-31", "2026-01-02"])
        self.assertEqual(st.operations[1].value_date, "2026-01-01")

    def test_operation_booked_just_before_the_period(self):
        st = bnp.parse(self.pdf(period=((2026, 10, 21), (2026, 11, 21)),
                                ops=[("20.10", "CARTE A", "19.10", -100, []),
                                     ("02.11", "CARTE B", "02.11", -200, [])]))
        self.assertEqual([o.date for o in st.operations], ["2026-10-20", "2026-11-02"])
        # across a year boundary the early day belongs to the previous year
        st = bnp.parse(self.pdf(period=((2026, 1, 1), (2026, 2, 1)),
                                ops=[("31.12", "CARTE C", "31.12", -100, [])]))
        self.assertEqual(st.operations[0].date, "2025-12-31")

    def test_operation_far_before_the_period_rejected(self):
        with self.assertRaisesRegex(StatementError, "outside the statement period"):
            bnp.parse(self.pdf(period=((2026, 10, 21), (2026, 11, 21)),
                               ops=[("16.10", "CARTE A", "16.10", -100, [])]))

    def test_legacy_accent_encoding(self):
        # Pre-April-2024 files: "é" printed as "Ø" in headers, months and labels.
        for period in (((2025, 11, 21), (2025, 12, 21)), ((2026, 1, 21), (2026, 2, 21)),
                       ((2025, 7, 21), (2025, 8, 21))):  # décembre, février, août
            st = bnp.parse(self.pdf(legacy_accents=True, period=period,
                                    ops=[(f"{period[1][2]:02d}.{period[1][1]:02d}",
                                          "PRÉLEVEMENT FICTIF", f"{period[1][2]:02d}.{period[1][1]:02d}",
                                          -500, ["Détail éèé"])]))
            self.assertEqual((st.period_start, st.period_end),
                             (f"{period[0][0]}-{period[0][1]:02d}-21",
                              f"{period[1][0]}-{period[1][1]:02d}-21"))
            self.assertEqual(st.operations[0].label, "PRÉLEVEMENT FICTIF")
            self.assertEqual(st.operations[0].details, ["Détail éèé"])

    def test_pre_2016_06_layout(self):
        ops = [("27.05", "CARTE CAFE FICTIF", "26.05", -450, []),
               ("02.06", "VIR SALAIRE EMPLOYEUR FICTIF", "02.06", 1234500, ["REF 0000TEST"]),
               ("05.06", "PRLV LOYER", "05.06", -72000, ["ECHEANCE", "MANDAT 000"])]
        st = bnp.parse(self.pdf(ops=ops, opening=-5000, legacy_layout=True, legacy_accents=True,
                                period=((2016, 5, 24), (2016, 6, 24))))
        self.assertEqual([(o.date, o.amount_cents) for o in st.operations],
                         [("2016-05-27", -450), ("2016-06-02", 1234500), ("2016-06-05", -72000)])
        self.assertEqual(st.opening_cents, -5000)  # DEBITEUR
        self.assertEqual(st.closing_cents, -5000 - 450 + 1234500 - 72000)
        self.assertEqual(st.operations[0].value_date, "2016-05-26")
        # the amount-looking detail stays a detail; the real amount is the one in the column
        self.assertEqual(st.operations[2].details, ["ECHEANCE", "MANDAT 000", "REF 000 99,99 EUR"])

    def test_pre_2016_06_multi_page_and_year_boundary(self):
        many = [(f"{d:02d}.01", f"CARTE {d}", f"{d:02d}.01", -100 * d, []) for d in range(1, 15)]
        st = bnp.parse(self.pdf(ops=many, per_page=5, legacy_layout=True,
                                period=((2015, 12, 24), (2016, 1, 24))))
        self.assertEqual(len(st.operations), 14)

    def test_month_names_tolerate_garbled_accents(self):
        for token, number in (("fevrier", 2), ("fvrier", 2), ("decembre", 12), ("dcembre", 12),
                              ("aout", 8), ("aot", 8), ("janvier", 1), ("septembre", 9)):
            self.assertEqual(bnp._month(token), number, token)
        self.assertIsNone(bnp._month("foobar"))

    def test_wrong_closing_balance_rejected(self):
        with self.assertRaises(ReconciliationError) as ctx:
            bnp.parse(self.pdf(closing=1))
        self.assertNotRegex(str(ctx.exception), r"\d")  # no amount in the message

    def test_wrong_printed_totals_rejected(self):
        with self.assertRaises(ReconciliationError):
            bnp.parse(self.pdf(totals=(1, 200000 + 12050)))

    def test_misread_amount_would_be_caught(self):
        # A statement whose printed lines disagree with its totals: one amount altered.
        bad = [OPS[0][:3] + (-451, [])] + OPS[1:]
        path = build(self.tmp / "bad.pdf", bad, 150000,
                     totals=(450 + 72000, 200000 + 12050))
        with self.assertRaises(ReconciliationError):
            bnp.parse(path)

    def test_not_a_statement(self):
        junk = self.tmp / "junk.pdf"
        junk.write_bytes(b"not a pdf")
        with self.assertRaises(StatementError):
            bnp.parse(junk)
        from reportlab.pdfgen import canvas
        other = self.tmp / "other.pdf"
        c = canvas.Canvas(str(other))
        c.drawString(100, 700, "FACTURE")
        c.save()
        with self.assertRaises(StatementError):
            bnp.parse(other)

    def test_chain_checks(self):
        from bank_explorer.statements.chain import check_chain

        def stmt(name, start, end, opening, ops):
            return bnp.parse(build(self.tmp / name, ops, opening, period=(start, end)))

        a = stmt("a.pdf", (2026, 1, 21), (2026, 2, 21), 1000, [("05.02", "X", "05.02", -300, [])])
        b = stmt("b.pdf", (2026, 2, 21), (2026, 3, 21), 700, [("05.03", "Y", "05.03", 200, [])])
        self.assertEqual(check_chain([b, a]), [])  # contiguous, balances chain
        broken = stmt("c.pdf", (2026, 2, 21), (2026, 3, 21), 999, [])
        self.assertEqual(check_chain([a, broken]),
                         ["BALANCE BREAK at 2026-02-21: closing differs from next opening"])
        later = stmt("d.pdf", (2026, 4, 21), (2026, 5, 21), 900, [])
        self.assertEqual(check_chain([a, later]), ["GAP between 2026-02-21 and 2026-04-21"])
        self.assertEqual(check_chain([a, a]),
                         ["DUPLICATE period 2026-01-21..2026-02-21 (identical balances)"])
        overlap = stmt("e.pdf", (2026, 2, 1), (2026, 3, 1), 700, [])
        self.assertTrue(check_chain([a, overlap])[0].startswith("OVERLAP"))

    def test_cli_plan_reports_duplicates_without_content(self):
        d = self.tmp / "plan"
        d.mkdir()
        one = [("05.02", "CARTE CAFE FICTIF", "05.02", -300, [])]
        two = [("05.03", "CARTE AUTRE FICTIF", "05.03", -50, [])]
        build(d / "a.pdf", one, 100000, period=((2026, 1, 21), (2026, 2, 21)))
        build(d / "b.pdf", two, 100000 - 300, period=((2026, 2, 21), (2026, 3, 21)))
        build(d / "c.pdf", two, 100000 - 300, period=((2026, 2, 21), (2026, 3, 21)))  # copy of b
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["statements", "plan", str(d)])
        text = out.getvalue()
        self.assertIn("3 statement(s) -> 2 kept", text)
        self.assertIn("REDUNDANT  2026-02-21..2026-03-21", text)
        self.assertEqual(code, 0)
        for leak in ("CAFE", "AUTRE", "1000", "300"):
            self.assertNotIn(leak, text)

    def test_cli_check_prints_no_content(self):
        d = self.tmp / "stmts"
        d.mkdir()
        build(d / "RLV_CHQ_00000000000000000000000_20260121.pdf", OPS, 150000)
        build(d / "RLV_CHQ_00000000000000000000000_20260221.pdf", OPS, 150000, closing=7)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["statements", "check", str(d)])
        text = out.getvalue()
        self.assertEqual(code, 1)  # one file rejected
        self.assertIn("OK", text)
        self.assertIn("REJECTED", text)
        self.assertIn("2 file(s): 1 OK, 1 rejected", text)
        self.assertIn("Chain between consecutive statements: 0 issue(s).", text)
        for leak in ("CAFE", "SALAIRE", "2000,00", "00000000000000000000000"):
            self.assertNotIn(leak, text + err.getvalue())


if __name__ == "__main__":
    unittest.main()
