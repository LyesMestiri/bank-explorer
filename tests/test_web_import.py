"""Import page tests: synthetic statements, the only write path of the viewer."""
import re
import sqlite3
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from bank_explorer import store

try:
    from fastapi.testclient import TestClient

    from bank_explorer.web import create_app
    from tests.synthetic_statement import build
except ModuleNotFoundError:
    raise unittest.SkipTest("web extra, pdf extra or reportlab not installed")

JAN = [("05.02", "CARTE CAFE FICTIF", "05.02", -450, []),
       ("10.02", "VIR SALAIRE EMPLOYEUR FICTIF", "10.02", 200000, [])]
FEB = [("05.03", "CARTE LIBRAIRIE IMAGINAIRE", "05.03", -1250, [])]


class ImportPageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "releves"
        (self.root / "banque" / "courant").mkdir(parents=True)
        (self.root / "vide").mkdir()
        build(self.root / "banque/courant/a.pdf", JAN, 100000, period=((2026, 1, 21), (2026, 2, 21)))
        build(self.root / "banque/courant/b.pdf", FEB, 100000 - 450 + 200000,
              period=((2026, 2, 21), (2026, 3, 21)))
        self.db = self.tmp / "data" / "bank-explorer.db"
        store.connect(self.db).close()
        self.client = TestClient(create_app(self.db, self.root), base_url="http://127.0.0.1")
        self.token = re.search(r'name="token" value="([^"]+)"', self.client.get("/imports").text).group(1)

    def post(self, path, token=None, headers=None, **fields):
        data = {"token": self.token if token is None else token, "folder": "banque/courant",
                "account": "bnp-web", "bank": "Banque Demo", "name": "Courant", **fields}
        return self.client.post(path, content=urllib.parse.urlencode(data),
                                headers={"Content-Type": "application/x-www-form-urlencoded",
                                         **(headers or {})})

    def count(self, table="transactions"):
        return sqlite3.connect(self.db).execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_page_lists_only_folders_with_pdfs(self):
        page = self.client.get("/imports").text
        self.assertIn('value="banque/courant"', page)
        self.assertNotIn("vide", page)

    def test_disabled_without_statements_dir(self):
        off = TestClient(create_app(self.db), base_url="http://127.0.0.1")
        self.assertIn("Import désactivé", off.get("/imports").text)
        r = off.post("/imports/run", content="token=x", headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(r.status_code, 403)  # no valid token without the feature page
        self.assertEqual(self.count(), 0)

    def test_preview_writes_nothing_then_confirm_imports(self):
        r = self.post("/imports/preview")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Aperçu, rien n'est écrit", r.text)
        self.assertIn("Confirmer l'import", r.text)
        self.assertEqual((self.count(), self.count("imports"), self.count("accounts")), (0, 0, 0))
        r = self.post("/imports/run")
        self.assertIn("Import terminé", r.text)
        self.assertEqual((self.count(), self.count("imports")), (3, 2))
        self.assertIn("bnp-web", self.client.get("/imports").text)  # history
        for leak in ("CAFE", "SALAIRE", "2000,00"):
            self.assertNotIn(leak, r.text)

    def test_import_is_idempotent(self):
        self.post("/imports/run")
        r = self.post("/imports/run")
        self.assertIn("2 déjà importé(s)", r.text)
        self.assertEqual(self.count(), 3)

    def test_token_is_required(self):
        for token in ("", "wrong"):
            self.assertEqual(self.post("/imports/run", token=token).status_code, 403)
        self.assertEqual(self.count(), 0)

    def test_foreign_origin_rejected(self):
        r = self.post("/imports/run", headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)
        ok = self.post("/imports/preview", headers={"Origin": "http://127.0.0.1:8765"})
        self.assertEqual(ok.status_code, 200)

    def test_foreign_host_rejected(self):
        self.assertEqual(self.post("/imports/run", headers={"Host": "evil.example"}).status_code, 400)

    def test_folder_must_stay_under_the_statements_directory(self):
        outside = self.tmp / "secret"
        outside.mkdir()
        build(outside / "x.pdf", [], 1, period=((2026, 1, 21), (2026, 2, 21)))
        for bad in ("../secret", str(outside), "banque/../../secret", "nope"):
            self.assertEqual(self.post("/imports/run", folder=bad).status_code, 400, bad)
        self.assertEqual(self.count(), 0)

    def test_account_alias_validated_and_bank_needed_for_new_account(self):
        self.assertEqual(self.post("/imports/run", account="Bad Alias!").status_code, 400)
        self.assertEqual(self.post("/imports/run", bank="").status_code, 400)  # new account, no bank
        self.assertEqual(self.count(), 0)

    def test_viewer_stays_read_only_elsewhere(self):
        for path in ("/", "/operations"):
            self.assertEqual(self.client.post(path).status_code, 405)


if __name__ == "__main__":
    unittest.main()
