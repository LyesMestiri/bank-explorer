"""Viewer tests, on the fictitious demo database only."""
import re
import tempfile
import unittest
from datetime import date
from pathlib import Path

from bank_explorer import store
from bank_explorer.services import demo, viewer

try:
    from fastapi.testclient import TestClient

    from bank_explorer.web import CSP, create_app, money
except ModuleNotFoundError:  # minimal install (sync only): viewer tests do not apply
    raise unittest.SkipTest("web extra not installed")

WEB = Path(__file__).parent.parent / "src/bank_explorer/web"


class WebTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp()) / "demo"
        demo.generate(cls.dir, today=date(2026, 11, 29))
        cls.db = cls.dir / "bank-explorer.db"
        cls.client = TestClient(create_app(cls.db, categories=cls.dir / "categories.toml"),
                                base_url="http://127.0.0.1")

    def test_pages_render(self):
        for url in ("/", "/accounts", "/operations", "/accounts/demo-courant"):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
        listing = self.client.get("/accounts").text
        for alias in ("demo-courant", "demo-carte", "demo-epargne", "demo-voyage"):
            self.assertIn(alias, listing)
        self.assertIn("****0000", listing)

    def test_unknown_account_and_missing_db(self):
        self.assertEqual(self.client.get("/accounts/nope").status_code, 404)
        empty = TestClient(create_app(self.dir / "absent.db"), base_url="http://127.0.0.1")
        self.assertEqual(empty.get("/").status_code, 503)

    def test_read_only(self):
        for method in ("post", "put", "delete", "patch"):
            self.assertEqual(getattr(self.client, method)("/").status_code, 405)
        self.assertEqual(self.client.get("/docs").status_code, 404)

    def test_host_header_checked(self):
        r = self.client.get("/", headers={"Host": "evil.example"})
        self.assertEqual(r.status_code, 400)

    def test_security_headers_and_no_external_resource(self):
        r = self.client.get("/")
        self.assertEqual(r.headers["Content-Security-Policy"], CSP)
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        for path in (WEB / "templates").glob("*.html"):
            self.assertIsNone(re.search(r"(src|href)=[\"']?(https?:)?//", path.read_text()), path)
        self.assertEqual(self.client.get("/static/htmx.min.js").status_code, 200)

    def test_chart_pages(self):
        r = self.client.get("/charts", follow_redirects=False)
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/charts/balances"))
        for url in ("/charts/balances", "/charts/balances?sel=1&account=demo-voyage&period=all",
                    "/charts/balances?sel=1&account=nope", "/charts/salaries",
                    "/charts/salaries?by=year&period=1y", "/charts/fees", "/charts/fees?by=bogus&period=x"):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
            self.assertEqual(r.headers["Content-Security-Policy"], CSP)
            self.assertNotIn(" style=", r.text, url)  # the CSP forbids inline styles
        page = self.client.get("/charts/balances").text
        self.assertEqual(page.count('class="chart line-chart"'), 1)  # first visit: EUR accounts
        self.assertIn("Total", page)
        self.assertIn("/static/charts.js", page)
        self.assertIn("Solde en CHF", self.client.get(
            "/charts/balances?sel=1&account=demo-voyage").text)
        sal = self.client.get("/charts/salaries").text
        self.assertIn("Societe Imaginaire", sal)
        self.assertIn('class="chart bar-chart"', sal)
        self.assertIn("Frais bancaires en CHF", self.client.get("/charts/fees").text)
        self.assertEqual(self.client.get("/static/charts.js").status_code, 200)

    def test_chart_pages_without_or_with_bad_rules(self):
        bare = TestClient(create_app(self.db), base_url="http://127.0.0.1")
        self.assertIn("Aucune règle de classement", bare.get("/charts/salaries").text)
        bad = Path(tempfile.mkdtemp()) / "categories.toml"
        bad.write_text('[[rule]]\ncategory = "frais"\nmatch = "("\n')
        broken = TestClient(create_app(self.db, categories=bad), base_url="http://127.0.0.1")
        r = broken.get("/charts/fees")
        self.assertEqual(r.status_code, 200)
        self.assertIn("rule 1, match: invalid", r.text)
        bad.write_text('[[rule]]\ncategory = "frais"\nseries = "Cotis"\nmatch = "COTISATION"\n')
        self.assertIn("Cotis", broken.get("/charts/fees").text)  # re-read when the file changes

    def test_pagination_with_htmx_partial(self):
        first = self.client.get("/accounts/demo-courant")
        self.assertIn("Charger la suite", first.text)
        rows1 = first.text.count("<tr")
        part = self.client.get("/accounts/demo-courant?page_n=2", headers={"HX-Request": "true"})
        self.assertNotIn("<html", part.text)  # fragment only
        self.assertGreater(part.text.count("<tr"), 1)
        self.assertGreater(rows1, 50)
        # pages are disjoint and complete
        conn = store.connect_readonly(self.db)
        total = conn.execute("SELECT COUNT(*) FROM transactions WHERE account='demo-courant'"
                             ).fetchone()[0]
        got, page = 0, 1
        while True:
            ops, more = viewer.operations(conn, "demo-courant", page)
            got += len(ops)
            if not more:
                break
            page += 1
        self.assertEqual(got, total)

    def test_order_is_newest_first(self):
        conn = store.connect_readonly(self.db)
        ops, _ = viewer.operations(conn, None, 1)
        dates = [o.date for o in ops]
        self.assertEqual(dates, sorted(dates, reverse=True))

    def test_deferred_card_debits_flagged_and_hideable(self):
        conn = store.connect_readonly(self.db)
        dups = viewer.probable_card_debits(conn)
        self.assertGreater(len(dups), 10)
        labels = {conn.execute("SELECT label FROM transactions WHERE account=? AND tx_key=?",
                               k).fetchone()[0] for k in dups}
        self.assertEqual(labels, {"DEBIT MENSUEL CARTE"})
        self.assertIn("doublon probable", self.client.get("/accounts/demo-courant").text)
        hidden = self.client.get("/accounts/demo-courant?hide=true").text
        self.assertNotIn("DEBIT MENSUEL CARTE", hidden)

    def test_card_account_echo_of_a_monthly_debit_is_flagged(self):
        # Real-world shape: a card account shows one fixed monthly line that the current
        # account also shows, same day and amount. Only the card-side echo is flagged;
        # a coincidence between two non-card accounts of the same bank is not.
        tmp = Path(tempfile.mkdtemp())
        conn = store.connect(tmp / "e.db")
        for alias, name in (("main", "Compte courant"), ("card", "Carte Visa Premium"),
                            ("saving", "Livret")):
            conn.execute("INSERT INTO accounts (alias, bank, name) VALUES (?, 'B', ?)", (alias, name))
        rows = [("main", "m1", "2026-01-12", -990), ("card", "c1", "2026-01-12", -990),
                ("main", "m2", "2026-02-12", -990), ("card", "c2", "2026-02-12", -990),
                ("main", "m3", "2026-03-05", 500), ("saving", "s1", "2026-03-05", 500),   # coincidence
                ("card", "c3", "2026-03-20", -1234)]                                      # no twin
        for acc, key, day, cents in rows:
            conn.execute("INSERT INTO transactions (account, tx_key, booking_date, amount_cents, currency,"
                         " label, first_seen) VALUES (?, ?, ?, ?, 'EUR', 'X', 'x')", (acc, key, day, cents))
        conn.commit()
        self.assertEqual(viewer.probable_card_debits(conn), {("card", "c1"), ("card", "c2")})
        # two card rows, one twin: one-to-one
        conn.execute("INSERT INTO transactions (account, tx_key, booking_date, amount_cents, currency,"
                     " label, first_seen) VALUES ('card', 'c1b', '2026-01-12', -990, 'EUR', 'X', 'x')")
        conn.commit()
        self.assertEqual(len([k for k in viewer.probable_card_debits(conn) if k[1].startswith("c1")]), 1)

    def test_labels_are_escaped(self):
        tmp = Path(tempfile.mkdtemp())
        conn = store.connect(tmp / "x.db")
        conn.execute("INSERT INTO accounts (alias, bank) VALUES ('a', 'B')")
        conn.execute("INSERT INTO transactions (account, tx_key, booking_date, amount_cents,"
                     " currency, label, first_seen) VALUES ('a','k','2026-01-01',-100,'EUR',"
                     "'<script>alert(1)</script>','x')")
        conn.commit()
        conn.close()
        page = TestClient(create_app(tmp / "x.db"), base_url="http://127.0.0.1").get("/accounts/a")
        self.assertNotIn("<script>alert", page.text)
        self.assertIn("&lt;script&gt;", page.text)

    def test_pdf_rows_are_marked(self):
        tmp = Path(tempfile.mkdtemp())
        conn = store.connect(tmp / "x.db")
        conn.execute("INSERT INTO accounts (alias, bank) VALUES ('a', 'B')")
        for key, src in (("k1", "pdf"), ("k2", "api")):
            conn.execute("INSERT INTO transactions (account, tx_key, booking_date, amount_cents, currency,"
                         " label, first_seen, source) VALUES ('a', ?, '2026-01-01', -100, 'EUR', ?, 'x', ?)",
                         (key, f"OP {src}", src))
        conn.commit()
        conn.close()
        page = TestClient(create_app(tmp / "x.db"), base_url="http://127.0.0.1").get("/accounts/a").text
        self.assertEqual(page.count("relevé</span>"), 1)

    # --- dashboard ----------------------------------------------------------
    def test_dashboard_groups_by_bank_and_sums_per_currency(self):
        conn = store.connect_readonly(self.db)
        board = viewer.dashboard(conn)
        self.assertEqual([g.bank for g in board.banks], ["Banque Demo", "Neobanque Demo"])
        latest = {a.alias: a.balance_cents for g in board.banks for a in g.accounts}
        demo_bank = board.banks[0]
        self.assertEqual(demo_bank.totals, {"EUR": latest["demo-courant"] + latest["demo-carte"]
                                                   + latest["demo-epargne"]})
        self.assertEqual(board.totals["EUR"], demo_bank.totals["EUR"])  # CHF never added to EUR
        self.assertEqual(board.totals["CHF"], latest["demo-voyage"])
        # the card only owes the current month, so it stays small next to the current account
        self.assertLess(abs(latest["demo-carte"]), latest["demo-courant"])

    def test_dashboard_page(self):
        page = self.client.get("/").text
        self.assertIn("Total des comptes", page)
        self.assertEqual(page.count('class="hero-value'), 1)  # exactly one hero figure
        self.assertIn("hors EUR (non converti)", page)
        self.assertIn('href="/accounts/demo-voyage"', page)
        self.assertIn('class="logo monogram"', page)  # no logo downloaded in the demo: initials
        self.assertIn(">BD<", page)

    def test_stale_balance_is_marked_and_empty_db_has_a_message(self):
        tmp = Path(tempfile.mkdtemp())
        conn = store.connect(tmp / "s.db")
        conn.execute("INSERT INTO accounts (alias, bank, currency) VALUES ('livret', 'B', 'EUR')")
        conn.execute("INSERT INTO balances VALUES ('livret', 'CLBD', '2026-01-21', 1000, 'EUR', 'x')")
        conn.commit()
        conn.close()
        page = TestClient(create_app(tmp / "s.db"), base_url="http://127.0.0.1").get("/").text
        self.assertIn("ancien · au 21/01/2026", page)
        empty = Path(tempfile.mkdtemp())
        store.connect(empty / "e.db").close()
        self.assertIn("Aucun compte", TestClient(create_app(empty / "e.db"),
                                                 base_url="http://127.0.0.1").get("/").text)

    def test_balance_currency_wins_over_undeclared_account_currency(self):
        # Real case: an account declared "XXX" (no currency) with EUR balances.
        tmp = Path(tempfile.mkdtemp())
        conn = store.connect(tmp / "x.db")
        conn.execute("INSERT INTO accounts (alias, bank, currency) VALUES ('a', 'B', 'XXX')")
        conn.execute("INSERT INTO accounts (alias, bank, currency) VALUES ('b', 'B', 'EUR')")
        conn.execute("INSERT INTO balances VALUES ('a', 'CLBD', '2026-11-28', 1000, 'EUR', 'x')")
        conn.execute("INSERT INTO balances VALUES ('b', 'CLBD', '2026-11-28', 500, 'EUR', 'x')")
        conn.commit()
        board = viewer.dashboard(conn)
        self.assertEqual(board.totals, {"EUR": 1500})
        self.assertNotIn("XXX", TestClient(create_app(tmp / "x.db"), base_url="http://127.0.0.1").get("/").text)

    def test_recently_synced_account_is_never_stale(self):
        tmp = Path(tempfile.mkdtemp())
        conn = store.connect(tmp / "y.db")
        today = date.today().isoformat()
        conn.execute("INSERT INTO accounts (alias, bank, currency, last_sync) VALUES ('api', 'B', 'EUR', ?)", (today + "T08:00:00",))
        conn.execute("INSERT INTO accounts (alias, bank, currency) VALUES ('pdf', 'B', 'EUR')")
        for alias in ("api", "pdf"):  # both with an old reference date
            conn.execute("INSERT INTO balances VALUES (?, 'ITAV', '2026-01-05', 100, 'EUR', 'x')", (alias,))
        conn.commit()
        page = TestClient(create_app(tmp / "y.db"), base_url="http://127.0.0.1").get("/").text
        self.assertEqual(page.count("⚠ ancien"), 1)
        # the bank's own (older) balance date stays visible next to the sync date
        self.assertIn("solde donné par la banque au 05/01/2026 · synchronisé le", page)

    def test_logo_is_served_locally_and_sandboxed(self):
        tmp = Path(tempfile.mkdtemp())
        conn = store.connect(tmp / "l.db")
        conn.execute("INSERT INTO accounts (alias, bank, currency) VALUES ('a', 'Banque Test', 'EUR')")
        conn.commit()
        conn.close()
        (tmp / "logos").mkdir()
        (tmp / "logos" / "banque-test.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
        client = TestClient(create_app(tmp / "l.db"), base_url="http://127.0.0.1")
        self.assertIn('src="/logos/banque-test"', client.get("/").text)
        r = client.get("/logos/banque-test")
        self.assertEqual((r.status_code, r.headers["content-type"]), (200, "image/svg+xml"))
        self.assertTrue(r.headers["content-security-policy"].endswith("; sandbox"))
        for bad in ("../l.db", "BANQUE", "nope"):
            self.assertEqual(client.get(f"/logos/{bad}").status_code, 404, bad)

    def test_money_format(self):
        self.assertEqual(money(-123456, "EUR"), "\u22121\u202f234,56\u00a0\u20ac")
        self.assertEqual(money(72997, "CHF"), "729,97\u00a0CHF")
        self.assertEqual(money(5, "EUR"), "0,05\u00a0\u20ac")
        self.assertEqual(money(None), "-")


if __name__ == "__main__":
    unittest.main()
