"""Consent service: fictitious API answers only."""
import json
import tempfile
import time
import unittest
from pathlib import Path

from bank_explorer import store
from bank_explorer.config import Config, load_state, save_state
from bank_explorer.services import auth


def account(uid, iban, currency="EUR", product="Compte Demo"):
    return {"uid": uid, "account_id": {"iban": iban}, "currency": currency, "product": product}


class FakeClient:
    def __init__(self, accounts, session_id="sess-new"):
        self.accounts, self.session_id = accounts, session_id
        self.started = []

    def aspsps(self, country):
        return [{"name": "Banque Demo"}, {"name": "Autre Banque"}]

    def start_auth(self, bank, country, redirect_url, state, valid_until):
        self.started.append((bank, redirect_url, state))
        return {"url": f"https://bank.example/approve?state={state}"}

    def create_session(self, code):
        return {"session_id": self.session_id, "accounts": self.accounts,
                "access": {"valid_until": "2027-05-30T00:00:00+00:00"}}


def make_config(tmp: Path) -> Config:
    (tmp / "cfg").mkdir(mode=0o700)
    return Config(application_id="app-fictive-0000-1234", private_key=tmp / "cfg" / "private.key",
                  redirect_url="https://localhost:8443/callback", country="FR",
                  data_dir=tmp / "data", state_file=tmp / "cfg" / "state.json")


class AuthTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = make_config(self.tmp)

    def token_of(self, client):
        return client.started[-1][2]

    def test_first_link_creates_aliases(self):
        c = FakeClient([account("u1", "FR7600000000000000000001111"),
                        account("u2", "FR7600000000000000000002222", product="Livret")])
        url = auth.start(self.cfg, c, "Banque Demo")
        self.assertIn("state=", url)
        result = auth.finish(self.cfg, c, "code-1", self.token_of(c))
        self.assertEqual(result.new, ["banque-demo-1", "banque-demo-2"])
        state = load_state(self.cfg.state_file)
        self.assertEqual(state["pending"], {})
        text = self.cfg.state_file.read_text()
        self.assertNotIn("FR7600000000000000000001111", text)  # only the masked tail is kept
        self.assertIn("****1111", text)

    def test_renewal_keeps_aliases_and_drops_old_session(self):
        first = FakeClient([account("u1", "FR76...1111"), account("u2", "FR76...2222", "CHF")],
                           session_id="sess-old")
        auth.start(self.cfg, first, "Banque Demo")
        auth.finish(self.cfg, first, "c", self.token_of(first))
        state = load_state(self.cfg.state_file)
        state["sessions"]["sess-old"]["accounts"][0]["alias"] = "mon-courant"  # renamed by the user
        save_state(self.cfg.state_file, state)

        # New consent: new uids, same accounts, plus one new account.
        again = FakeClient([account("n1", "FR76...1111"), account("n2", "FR76...2222", "CHF"),
                            account("n3", "FR76...3333", product="Nouveau")])
        auth.start(self.cfg, again, "Banque Demo")
        conn = store.connect(self.tmp / "data" / "bank-explorer.db")
        result = auth.finish(self.cfg, again, "c2", self.token_of(again), conn)
        self.assertEqual(sorted(result.kept), ["banque-demo-2", "mon-courant"])
        self.assertEqual(result.new, ["banque-demo-1"])
        state = load_state(self.cfg.state_file)
        self.assertEqual(list(state["sessions"]), ["sess-new"])
        self.assertEqual({a["uid"] for a in state["sessions"]["sess-new"]["accounts"]}, {"n1", "n2", "n3"})
        rows = dict(conn.execute("SELECT alias, consent_until FROM accounts").fetchall())
        self.assertEqual(rows["mon-courant"][:10], "2027-05-30")

    def test_unknown_or_expired_token_is_refused(self):
        c = FakeClient([account("u1", "FR76...1111")])
        with self.assertRaises(auth.AuthError):
            auth.finish(self.cfg, c, "code", "never-issued")
        auth.start(self.cfg, c, "Banque Demo")
        token = self.token_of(c)
        state = load_state(self.cfg.state_file)
        state["pending"][token]["created"] = time.time() - auth.PENDING_TTL - 1
        save_state(self.cfg.state_file, state)
        with self.assertRaises(auth.AuthError):
            auth.finish(self.cfg, c, "code", token)
        self.assertEqual(load_state(self.cfg.state_file)["pending"], {})

    def test_token_is_single_use(self):
        c = FakeClient([account("u1", "FR76...1111")])
        auth.start(self.cfg, c, "Banque Demo")
        token = self.token_of(c)
        auth.finish(self.cfg, c, "code", token)
        with self.assertRaises(auth.AuthError):
            auth.finish(self.cfg, c, "code", token)

    def test_parse_redirect(self):
        self.assertEqual(auth.parse_redirect("https://localhost:8443/callback?state=s&code=c"), ("c", "s"))
        with self.assertRaises(auth.AuthError):
            auth.parse_redirect("https://localhost:8443/callback?error=access_denied&state=s")
        with self.assertRaises(auth.AuthError):
            auth.parse_redirect("https://localhost:8443/callback")

    def test_state_file_is_private(self):
        c = FakeClient([])
        auth.start(self.cfg, c, "Banque Demo")
        self.assertEqual(self.cfg.state_file.stat().st_mode & 0o777, 0o600)
        json.loads(self.cfg.state_file.read_text())


if __name__ == "__main__":
    unittest.main()
