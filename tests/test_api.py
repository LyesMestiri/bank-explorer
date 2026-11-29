"""API client and CLI flow tests, with a throwaway key and a fake HTTP layer.
No network call is made."""
import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.parse
from contextlib import redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from bank_explorer import cli
from bank_explorer.api import Client, make_jwt

APP_ID = "11111111-2222-3333-4444-555555555555"


def throwaway_key(tmp: Path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    path = tmp / "test.key"
    path.write_bytes(pem)
    return path, key.public_key()


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeApi:
    """Records requests and answers like the Enable Banking API (fictitious data)."""

    def __init__(self):
        self.requests = []

    def __call__(self, req, timeout=None):
        url = urllib.parse.urlparse(req.full_url)
        q = dict(urllib.parse.parse_qsl(url.query))
        self.requests.append((req.get_method(), url.path, q, req.headers))
        if url.path == "/auth":
            body = {"url": "https://bank.example/approve"}
        elif url.path == "/sessions":
            body = {"session_id": "sess-1",
                    "access": {"valid_until": "2027-05-28T12:00:00.123+00:00"},
                    "accounts": [{"uid": "acc-1", "currency": "EUR", "name": "Compte courant",
                                  "account_id": {"iban": "FR7600000000000000000001234"}}]}
        elif url.path.endswith("/balances"):
            body = {"balances": [{"balance_amount": {"amount": "10.00", "currency": "EUR"},
                                  "balance_type": "CLBD", "reference_date": "2026-11-28"}]}
        elif url.path.endswith("/transactions"):
            if "continuation_key" not in q:
                body = {"transactions": [self._tx("T1")], "continuation_key": "page2"}
            else:
                body = {"transactions": [self._tx("T2")]}
        else:
            body = {}
        return FakeResponse(json.dumps(body).encode())

    @staticmethod
    def _tx(ref):
        return {"entry_reference": ref, "booking_date": "2026-11-20", "status": "BOOK",
                "credit_debit_indicator": "DBIT",
                "transaction_amount": {"amount": "3.00", "currency": "EUR"},
                "remittance_information": ["TEST"]}


class JwtTest(unittest.TestCase):
    def test_signed_with_kid(self):
        path, pub = throwaway_key(Path(tempfile.mkdtemp()))
        token = make_jwt(APP_ID, path.read_bytes(), now=1_000_000_000)
        self.assertEqual(jwt.get_unverified_header(token)["kid"], APP_ID)
        claims = jwt.decode(token, pub, algorithms=["RS256"], audience="api.enablebanking.com",
                            options={"verify_exp": False})
        self.assertEqual(claims["iss"], "enablebanking.com")
        self.assertEqual(claims["exp"] - claims["iat"], 3600)


class FlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        key, _ = throwaway_key(self.tmp)
        cfg = self.tmp / "config.toml"
        cfg.write_text(f"""
[enablebanking]
application_id = "{APP_ID}"
private_key = "{key}"
redirect_url = "https://localhost:8443/callback"
[storage]
data_dir = "{self.tmp / 'data'}"
state_file = "{self.tmp / 'state.json'}"
""")
        self.argv = ["--config", str(cfg)]
        self.fake = FakeApi()
        orig = cli._client
        patcher = mock.patch.object(
            cli, "_client", lambda c: Client(c.application_id, c.private_key, opener=self.fake))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.assertIsNotNone(orig)

    def run_cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(self.argv + list(args))
        return code, out.getvalue()

    def test_full_flow(self):
        code, out = self.run_cli("auth", "start", "--bank", "Banque Fictive")
        self.assertEqual(code, 0)
        self.assertIn("https://bank.example/approve", out)
        state = json.loads((self.tmp / "state.json").read_text())
        token = next(iter(state["pending"]))
        self.assertEqual(oct(os.stat(self.tmp / "state.json").st_mode & 0o777), "0o600")

        code, _ = self.run_cli("auth", "finish", "https://localhost:8443/callback?code=c0de&state=bad")
        self.assertEqual(code, 1)

        code, out = self.run_cli("auth", "finish",
                                 f"https://localhost:8443/callback?code=c0de&state={token}")
        self.assertEqual(code, 0)
        self.assertIn("banque-fictive-1", out)
        self.assertIn("****1234", out)
        self.assertNotIn("FR76", out)
        self.assertNotIn("FR76", (self.tmp / "state.json").read_text())

        code, _ = self.run_cli("alias", "banque-fictive-1", "fictive-courant")
        self.assertEqual(code, 0)

        code, out = self.run_cli("sync")
        self.assertEqual(code, 0)
        self.assertIn("fictive-courant: 2 new operation(s)", out)
        self.assertNotIn("3.00", out)  # no amounts printed

        # The viewer's metadata: mirrored by the sync, no IBAN, no API identifier.
        import sqlite3
        db = sqlite3.connect(self.tmp / "data/bank-explorer.db")
        alias, bank, masked, until, last = db.execute(
            "SELECT alias, bank, iban_masked, consent_until, last_sync FROM accounts").fetchone()
        self.assertEqual((alias, bank, masked), ("fictive-courant", "Banque Fictive", "****1234"))
        self.assertTrue(until and last)
        self.assertNotIn("acc-1", " ".join(map(str, db.execute("SELECT * FROM accounts").fetchone())))

        code, out = self.run_cli("sync")
        self.assertIn("fictive-courant: 0 new operation(s) since 2026-11-10", out)

        code, out = self.run_cli("sync", "--diagnose", "--account", "fictive-courant")
        self.assertEqual(code, 0)
        self.assertIn("got 2 row(s), 2026-11-20 .. 2026-11-20", out)
        self.assertIn("'BOOK': 2", out)
        self.assertNotIn("TEST", out)  # no label printed

        code, _ = self.run_cli("sync", "--account", "unknown")
        self.assertEqual(code, 1)

        code, out = self.run_cli("status")
        self.assertIn("Banque Fictive", out)

        code, out = self.run_cli("export-csv")
        self.assertTrue((self.tmp / "data/csv/fictive-courant/2026.csv").exists())

        auth_headers = {h.get("Authorization", "")[:7] for _, _, _, h in self.fake.requests}
        self.assertEqual(auth_headers, {"Bearer "})

        # Bank that refuses more than 400 days: backfill settles on 395.
        limit = (date.today() - timedelta(days=400)).isoformat()
        real = self.fake.__call__

        def limited(req, timeout=None):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(req.full_url).query))
            if q.get("date_from", "9999") < limit:
                raise urllib.error.HTTPError(req.full_url, 422, "too old", {},
                                             io.BytesIO(b'{"error":"WRONG_TRANSACTIONS_PERIOD"}'))
            return real(req, timeout)

        patcher = mock.patch.object(
            cli, "_client", lambda c: Client(c.application_id, c.private_key, opener=limited))
        patcher.start()
        self.addCleanup(patcher.stop)
        code, out = self.run_cli("sync", "--backfill")
        self.assertEqual(code, 0)
        expected = (date.today() - timedelta(days=395)).isoformat()
        self.assertIn(f"0 new operation(s) since {expected}", out)


if __name__ == "__main__":
    unittest.main()
