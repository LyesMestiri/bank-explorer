"""Classification rules and chart data, on fictitious data only."""
import sqlite3
import subprocess
import tempfile
import tomllib
import unittest
from datetime import date, timedelta
from pathlib import Path

from bank_explorer import categories as cat
from bank_explorer import store
from bank_explorer.services import charts, demo

ROOT = Path(__file__).parent.parent


def rules(text: str) -> list[cat.Rule]:
    return cat.parse(tomllib.loads(text))


class RulesTest(unittest.TestCase):
    def test_first_matching_rule_wins_and_ignore_excludes(self):
        r = rules('''
            [[rule]]
            category = "ignorer"
            match = "FRAIS MEDICAUX"
            [[rule]]
            category = "frais"
            series = "Tout frais"
            match = "FRAIS"
        ''')
        self.assertEqual(cat.classify(r, "a", "REMBOURSEMENT FRAIS MEDICAUX", 500).category, "ignorer")
        self.assertEqual(cat.classify(r, "a", "FRAIS TENUE DE COMPTE", -300).series, "Tout frais")
        self.assertIsNone(cat.classify(r, "a", "LOYER", -300))

    def test_salary_defaults_to_credits_and_accounts_filter(self):
        r = rules('''
            [[rule]]
            category = "salaire"
            match = "EMPLOYEUR"
            accounts = ["courant"]
        ''')
        self.assertIsNotNone(cat.classify(r, "courant", "VIR /DE EMPLOYEUR", 100))
        self.assertIsNone(cat.classify(r, "courant", "VIR /DE EMPLOYEUR", -100))  # a debit
        self.assertIsNone(cat.classify(r, "livret", "VIR /DE EMPLOYEUR", 100))

    def test_normalise_joins_pdf_lines(self):
        text = cat.normalise("COTISATION A UNE OFFRE |  GROUPEE DE SERVICES", "BANQUE")
        self.assertEqual(text, "COTISATION A UNE OFFRE GROUPEE DE SERVICES BANQUE")

    def test_invalid_files_name_the_rule_not_the_content(self):
        for text, needle in [
            ('[[rule]]\ncategory = "autre"\nmatch = "X"', "rule 1: category"),
            ('[[rule]]\ncategory = "frais"\nmatch = "("', "rule 1, match: invalid"),
            ('[[rule]]\ncategory = "frais"\nmatch = "X"\nmotif = "Y"', "unknown key"),
            ('[[rule]]\ncategory = "frais"\nmatch = "X"\namount_from = "X"', "capture group"),
            ('[[rule]]\ncategory = "salaire"\nmatch = "X"\nperiod = "week"', "period"),
            ('regles = 1', "unknown top-level"),
        ]:
            with self.assertRaises(cat.RulesError) as ctx:
                rules(text)
            self.assertIn(needle, str(ctx.exception))

    def test_fee_amount_read_in_label(self):
        r = rules('''
            [[rule]]
            category = "frais"
            match = "COMMISSION ?:"
            amount_from = 'COMMISSION ?: ?(\\d[\\d ]*,\\d\\d)'
        ''')
        text = "FACTURE CARTE HOTEL USA 45,00USD+COMMISSION : 1,35"
        rule = cat.classify(r, "a", text, -4275)
        self.assertEqual(cat.fee_cents(rule, text, -4275), 135)
        # the pattern matches but no amount can be read: the rule does not apply
        self.assertIsNone(cat.classify(r, "a", "COMMISSION : voir facture", -100))

    def test_fee_refund_counts_negative(self):
        r = rules('[[rule]]\ncategory = "frais"\nmatch = "COTISATION"')
        self.assertEqual(cat.fee_cents(r[0], "COTISATION", -920), 920)
        self.assertEqual(cat.fee_cents(r[0], "RETROCESSION COTISATION", 920), -920)


class PayMonthTest(unittest.TestCase):
    day = rules('[[rule]]\ncategory = "salaire"\nmatch = "X"')[0]
    label = rules('[[rule]]\ncategory = "salaire"\nmatch = "X"\nperiod = "label"')[0]
    booking = rules('[[rule]]\ncategory = "salaire"\nmatch = "X"\nperiod = "booking"')[0]

    def test_day_rule(self):
        self.assertEqual(cat.pay_month(self.day, "2024-02-02", ""), "2024-01")  # early: last month
        self.assertEqual(cat.pay_month(self.day, "2025-01-10", ""), "2024-12")
        self.assertEqual(cat.pay_month(self.day, "2024-05-31", ""), "2024-05")  # late: this month
        self.assertEqual(cat.pay_month(self.booking, "2024-02-02", ""), "2024-02")

    def test_label_rule(self):
        for booked, text, expected in [("2025-04-22", "EXTRAS FEVRIER 2025", "2025-02"),
                                       ("2025-01-02", "PAIE 12-2024", "2024-12"),
                                       ("2023-06-01", "SALAIRE 2023-05-0074", "2023-05"),
                                       ("2024-09-02", "PAIE AOÛT 2024", "2024-08")]:
            self.assertEqual(cat.pay_month(self.label, booked, text), expected, text)

    def test_label_out_of_window_falls_back_to_day(self):
        # a month after the payment, or too old, is not believed
        self.assertEqual(cat.pay_month(self.label, "2024-11-04", "PAIE DECEMBRE 2024"), "2024-10")
        self.assertEqual(cat.pay_month(self.label, "2024-11-28", "PAIE MARS 2024"), "2024-11")
        self.assertEqual(cat.pay_month(self.label, "2024-11-28", "MAIL 2024"), "2024-11")


class BalanceSeriesTest(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(Path(tempfile.mkdtemp()) / "t.db")

    def add(self, day, cents, key):
        self.conn.execute(
            "INSERT INTO transactions (account, tx_key, booking_date, amount_cents, currency, "
            "first_seen) VALUES ('a', ?, ?, ?, 'EUR', 'x')", (key, day, cents))

    def anchor(self, day, cents):
        self.conn.execute(
            "INSERT INTO balances (account, balance_type, reference_date, amount_cents, currency, "
            "fetched_at) VALUES ('a', 'CLBD', ?, ?, 'EUR', 'x')", (day, cents))

    def test_walks_back_from_latest_balance(self):
        self.add("2026-01-02", 1000, "1")
        self.add("2026-01-04", -300, "2")
        self.anchor("2026-01-05", 5700)
        s = charts.balance_series(self.conn, "a")
        pts = dict(s.points)
        self.assertEqual(s.points[0], ("2026-01-01", 5000))  # opening, the day before
        self.assertEqual((pts["2026-01-02"], pts["2026-01-03"], pts["2026-01-04"]), (6000, 6000, 5700))
        self.assertEqual(s.points[-1][0], date.today().isoformat())
        self.assertEqual(s.gaps, 0)

    def test_older_known_balance_restarts_the_walk_and_counts_a_gap(self):
        self.add("2026-01-02", 1000, "1")
        self.add("2026-01-10", -300, "2")
        self.anchor("2026-01-05", 6100)  # says 6100, the operations say 6000: a missing +100
        self.anchor("2026-01-12", 5700)
        s = charts.balance_series(self.conn, "a")
        pts = dict(s.points)
        self.assertEqual(s.gaps, 1)
        self.assertEqual(pts["2026-01-05"], 6100)  # known balance shown as is
        self.assertEqual(pts["2026-01-02"], 6100)
        self.assertEqual(pts["2026-01-01"], 5100)

    def test_operations_after_latest_balance_move_it_forward(self):
        today = date.today()
        self.anchor((today - timedelta(days=3)).isoformat(), 1000)
        self.add((today - timedelta(days=1)).isoformat(), -250, "1")
        self.assertEqual(charts.balance_series(self.conn, "a").points[-1], (today.isoformat(), 750))

    def test_no_known_balance(self):
        self.add("2026-01-02", 1000, "1")
        self.assertIsNone(charts.balance_series(self.conn, "a"))

    def test_total_and_thin(self):
        a = charts.BalanceSeries("a", "EUR", [("2026-01-01", 10), ("2026-01-02", 20)])
        b = charts.BalanceSeries("b", "EUR", [("2026-01-02", 5), ("2026-01-03", 7)])
        self.assertEqual(charts.total_series([a, b]),
                         [("2026-01-01", 10), ("2026-01-02", 25), ("2026-01-03", 27)])
        start = date(2020, 1, 1)
        pts = [((start + timedelta(days=i)).isoformat(), i) for i in range(2000)]
        thin = charts.thin(pts)
        self.assertLess(len(thin), 300)
        self.assertEqual((thin[0], thin[-1]), (pts[0], pts[-1]))


class DemoChartsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp()) / "demo"
        demo.generate(cls.dir, today=date(2026, 11, 29))
        cls.conn = sqlite3.connect(f"file:{cls.dir / 'bank-explorer.db'}?mode=ro", uri=True)
        cls.rules = cat.load(cls.dir / "categories.toml")

    def test_demo_rules_file_is_private(self):
        self.assertEqual((self.dir / "categories.toml").stat().st_mode & 0o777, 0o600)

    def test_salaries_by_pay_month(self):
        b = charts.breakdown(self.conn, self.rules, "salaire")
        self.assertEqual(b.series, ["Employeur Fictif", "Societe Imaginaire", "Extras"])
        months = b.monthly["EUR"]
        # one pay per month, no hole at the change of employer, 13th month in December
        main = [m for m in charts.month_range(min(months), "2026-10")
                if not set(months.get(m, {})) & {"Employeur Fictif", "Societe Imaginaire"}]
        self.assertEqual(main, [])
        self.assertEqual(months["2025-12"]["Societe Imaginaire"], 260000 + 130000)
        # extras paid about two months late count for the month in their label
        extras = [it for it in b.items if it.series == "Extras"]
        self.assertTrue(extras and all(it.month < it.date[:7] for it in extras))

    def test_fees_with_commission_refund_and_ignored_refund(self):
        b = charts.breakdown(self.conn, self.rules, "frais")
        self.assertIn("CHF", b.monthly)
        foreign = [it for it in b.items if it.series.startswith("Commissions")]
        self.assertTrue(foreign and all(0 < it.value_cents < -it.amount_cents for it in foreign))
        self.assertTrue(any(it.value_cents < 0 for it in b.items))  # the refunded fee
        self.assertFalse(any("MEDICAUX" in it.label for it in b.items))

    def test_demo_balances_agree_with_operations(self):
        s = charts.balance_series(self.conn, "demo-courant")
        self.assertGreater(s.anchors, 5)
        self.assertEqual(s.gaps, 0)

    def test_rule_counts(self):
        stats = charts.rule_counts(self.conn, self.rules)
        self.assertTrue(all(s["operations"] > 0 for s in stats))


class PublicRepositoryTest(unittest.TestCase):
    def test_example_rules_parse(self):
        self.assertTrue(cat.load(ROOT / "categories.example.toml"))

    def test_no_real_rules_file_is_tracked(self):
        try:
            tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True,
                                     text=True, check=True).stdout.split()
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("not a git checkout")
        rules_files = [f for f in tracked if f.endswith("categories.toml")]
        self.assertEqual(rules_files, [])


if __name__ == "__main__":
    unittest.main()
