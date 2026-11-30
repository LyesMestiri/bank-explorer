"""Config parsing on a fictitious file."""
import tempfile
import unittest
from pathlib import Path

from bank_explorer.config import load_config

BASE = """
[enablebanking]
application_id = "app-fictive"
private_key = "~/k.pem"
redirect_url = "https://localhost:8443/callback"
[storage]
data_dir = "/tmp/fictive"
"""


class ConfigTest(unittest.TestCase):
    def load(self, text):
        path = Path(tempfile.mkdtemp()) / "config.toml"
        path.write_text(text)
        return load_config(str(path))

    def test_web_section_is_optional(self):
        cfg = self.load(BASE)
        self.assertIsNone(cfg.tls_cert)
        self.assertIsNone(cfg.tls_key)

    def test_web_tls_paths_are_expanded(self):
        cfg = self.load(BASE + '[web]\ntls_cert = "~/c.pem"\ntls_key = "~/k-tls.pem"\n')
        self.assertEqual(cfg.tls_cert, Path.home() / "c.pem")
        self.assertEqual(cfg.tls_key, Path.home() / "k-tls.pem")

    def test_rules_file_defaults_next_to_the_config(self):
        path = Path(tempfile.mkdtemp()) / "config.toml"
        path.write_text(BASE)
        self.assertEqual(load_config(str(path)).categories, path.parent / "categories.toml")
        cfg = self.load(BASE + '[web]\ncategories = "~/regles.toml"\n')
        self.assertEqual(cfg.categories, Path.home() / "regles.toml")


if __name__ == "__main__":
    unittest.main()
