"""Setup pages: fictitious config and fake API client, never the real ones."""
import re
import sqlite3
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from bank_explorer import store
from bank_explorer.config import load_state
from tests.test_auth import FakeClient, account, make_config

try:
    from fastapi.testclient import TestClient

    from bank_explorer.web import create_app
    from bank_explorer.web.setup import SetupOptions, serves_redirect
except ModuleNotFoundError:
    raise unittest.SkipTest("web extra not installed")

FORM = {"Content-Type": "application/x-www-form-urlencoded"}


class SetupPagesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = make_config(self.tmp)
        self.db = self.cfg.db_path
        store.connect(self.db).close()
        self.api = FakeClient([account("u1", "FR76...1111"), account("u2", "FR76...2222", "CHF")])
        opts = SetupOptions(self.cfg, self.tmp / "cfg" / "config.toml", self.api, auto_callback=True)
        self.client = TestClient(create_app(self.db, setup=opts), base_url="http://127.0.0.1")
        page = self.client.get("/setup").text
        self.token = re.search(r'name="token" value="([^"]+)"', page).group(1)

    def post(self, path, headers=None, **fields):
        return self.client.post(path, content=urllib.parse.urlencode({"token": self.token, **fields}),
                                headers={**FORM, **(headers or {})}, follow_redirects=False)

    def link(self):
        r = self.post("/setup/link", bank="Banque Demo")
        self.assertEqual(r.status_code, 200, r.text)
        return re.search(r"state=([\w-]+)", r.text).group(1)

    def test_disabled_without_setup(self):
        off = TestClient(create_app(self.db), base_url="http://127.0.0.1")
        self.assertIn("Réglages désactivés", off.get("/setup").text)
        self.assertEqual(off.get("/callback?code=c&state=s").status_code, 404)
        r = off.post("/setup/link", content=f"token={self.token}&bank=Banque+Demo", headers=FORM)
        self.assertEqual(r.status_code, 404)  # the route refuses before even reading the form

    def test_page_shows_no_secret(self):
        page = self.client.get("/setup").text
        self.assertIn("…1234", page)
        self.assertNotIn("app-fictive-0000-1234", page)
        self.assertIn('<option value="Banque Demo">', page)
        self.assertIn("retour automatique actif", page)

    def test_link_then_automatic_callback(self):
        state = self.link()
        r = self.client.get(f"/callback?state={state}&code=code-1")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Banque Demo liée", r.text)
        self.assertIn("banque-demo-1", r.text)
        self.assertNotIn("sess-new", r.text)
        aliases = [a for (a,) in sqlite3.connect(self.db).execute("SELECT alias FROM accounts")]
        self.assertEqual(sorted(aliases), ["banque-demo-1", "banque-demo-2"])
        again = self.client.get(f"/callback?state={state}&code=code-1")  # single use
        self.assertEqual(again.status_code, 400)

    def test_paste_fallback(self):
        state = self.link()
        r = self.post("/setup/finish", redirect=f"https://localhost:8443/callback?code=c&state={state}")
        self.assertIn("Banque Demo liée", r.text)

    def test_bank_refusal_and_unknown_bank(self):
        r = self.client.get("/callback?error=access_denied&state=x")
        self.assertIn("La banque a refusé", r.text)
        r = self.post("/setup/link", headers={"HX-Request": "true"}, bank="Banque Inventée")
        self.assertEqual(r.status_code, 400)
        self.assertIn('class="banner warn"', r.text)  # readable for HTMX, not JSON

    def test_referrer_policy_lets_browsers_send_the_origin(self):
        # "no-referrer" makes browsers send "Origin: null" on POSTs: every form would be refused.
        self.assertEqual(self.client.get("/setup").headers["Referrer-Policy"], "same-origin")
        r = self.post("/setup/link", headers={"Origin": "https://localhost:8443"}, bank="Banque Demo")
        self.assertEqual(r.status_code, 200)

    def test_csrf_and_origin(self):
        r = self.client.post("/setup/link", content="token=wrong&bank=Banque+Demo", headers=FORM)
        self.assertEqual(r.status_code, 403)
        r = self.post("/setup/link", headers={"Origin": "https://evil.example"}, bank="Banque Demo")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.api.started, [])

    def test_rename_alias(self):
        state = self.link()
        self.client.get(f"/callback?state={state}&code=c")
        r = self.post("/setup/alias", old="banque-demo-1", new="demo-courant")
        self.assertEqual(r.status_code, 303)
        aliases = {a["alias"] for s in load_state(self.cfg.state_file)["sessions"].values()
                   for a in s["accounts"]}
        self.assertIn("demo-courant", aliases)
        bad = self.post("/setup/alias", old="demo-courant", new="Pas Valide")
        self.assertEqual(bad.status_code, 400)

    def test_dashboard_warns_before_consent_expires(self):
        conn = store.connect(self.db)
        conn.execute("INSERT INTO accounts (alias, bank, name, currency, iban_masked, consent_until) "
                     "VALUES ('x', 'Banque Demo', 'C', 'EUR', '-', date('now', '+5 days'))")
        conn.commit()
        page = self.client.get("/").text
        self.assertIn("consentement qui expire dans", page)
        self.assertIn('href="/setup">Renouveler', page)

    def test_serves_redirect(self):
        url = "https://localhost:8443/callback"
        self.assertTrue(serves_redirect(url, True, 8443))
        self.assertFalse(serves_redirect(url, False, 8443))
        self.assertFalse(serves_redirect(url, True, 8765))
        self.assertFalse(serves_redirect("https://example.com:8443/cb", True, 8443))


if __name__ == "__main__":
    unittest.main()
