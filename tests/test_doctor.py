"""Doctor tests: fictitious config and throwaway key, no network."""
import io
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from bank_explorer import cli, store
from bank_explorer.api import Client
from tests.test_api import APP_ID, FakeApi, throwaway_key


def make_env(tmp: Path, key_mode=0o600):
    conf = tmp / "conf"
    conf.mkdir(mode=0o700)
    key, _ = throwaway_key(conf)
    key.chmod(key_mode)
    cfg = conf / "config.toml"
    cfg.write_text(f"""
[enablebanking]
application_id = "{APP_ID}"
private_key = "{key}"
redirect_url = "https://localhost:8443/callback"
[storage]
data_dir = "{tmp / 'data'}"
state_file = "{conf / 'state.json'}"
""")
    cfg.chmod(0o600)
    return cfg, key


class DoctorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def run_doctor(self, cfg, key, *extra, opener=None):
        out = io.StringIO()
        client = Client(APP_ID, key, opener=opener or FakeApi())
        with redirect_stdout(out), mock.patch.object(cli, "_client", lambda c: client):
            code = cli.main(["--config", str(cfg), "doctor", *extra])
        return code, out.getvalue()

    def test_healthy_setup(self):
        cfg, key = make_env(self.tmp)
        store.connect(self.tmp / "data/bank-explorer.db").close()
        code, out = self.run_doctor(cfg, key)
        self.assertIn("OK       API reachable and request signature accepted", out)
        # On an empty state, only "no bank linked" is expected to fail.
        self.assertEqual([l for l in out.splitlines() if l.startswith("PROBLEM")],
                         ["PROBLEM  at least one bank is linked  -> run 'auth start'"])
        self.assertEqual(code, 1)

    def test_loose_key_permissions_flagged(self):
        cfg, key = make_env(self.tmp, key_mode=0o644)
        code, out = self.run_doctor(cfg, key, "--offline")
        self.assertIn("PROBLEM  private key is private", out)
        self.assertEqual(code, 1)

    def test_rules_file_checked_when_present(self):
        cfg, key = make_env(self.tmp)
        _, out = self.run_doctor(cfg, key, "--offline")
        self.assertNotIn("rules file", out)  # optional: no line when absent
        rules = cfg.parent / "categories.toml"
        rules.write_text('[[rule]]\ncategory = "frais"\nmatch = "SECRET_EMPLOYER("\n')
        rules.chmod(0o644)
        _, out = self.run_doctor(cfg, key, "--offline")
        self.assertIn("PROBLEM  rules file (categories) is private", out)
        self.assertIn("PROBLEM  rules file is valid", out)
        self.assertNotIn("SECRET_EMPLOYER", out)

    def test_never_prints_values(self):
        cfg, key = make_env(self.tmp)
        _, out = self.run_doctor(cfg, key)
        for secret in (APP_ID, str(self.tmp), "BEGIN"):
            self.assertNotIn(secret, out)

    def test_network_failure_reported_without_detail(self):
        cfg, key = make_env(self.tmp)

        def down(req, timeout=None):
            raise urllib.error.URLError("secret-host.example unreachable")

        _, out = self.run_doctor(cfg, key, opener=down)
        self.assertIn("network unreachable", out)
        self.assertNotIn("secret-host", out)

    def test_offline_makes_no_request(self):
        cfg, key = make_env(self.tmp)
        fake = FakeApi()
        self.run_doctor(cfg, key, "--offline", opener=fake)
        self.assertEqual(fake.requests, [])

    def test_stale_schema_flagged(self):
        cfg, key = make_env(self.tmp)
        db = self.tmp / "data/bank-explorer.db"
        db.parent.mkdir()
        import sqlite3
        sqlite3.connect(db).close()  # empty database: version 0
        _, out = self.run_doctor(cfg, key, "--offline")
        self.assertIn("PROBLEM  database schema is up to date", out)


if __name__ == "__main__":
    unittest.main()
