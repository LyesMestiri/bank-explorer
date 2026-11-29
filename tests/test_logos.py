"""Logo download tests: fake bank list and fake HTTP, no network."""
import io
import tempfile
import unittest
from pathlib import Path

from bank_explorer.services import logos


class FakeClient:
    def __init__(self, entries):
        self.entries = entries
        self.calls = 0

    def aspsps(self, country):
        self.calls += 1
        return self.entries


class FakeResp(io.BytesIO):
    def __init__(self, data, ctype):
        super().__init__(data)
        self.headers = {"Content-Type": ctype}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener_for(table):
    seen = []

    def opener(req, timeout=None):
        seen.append(req.full_url)
        data, ctype = table[req.full_url]
        return FakeResp(data, ctype)
    opener.seen = seen
    return opener


class LogoTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp()) / "logos"

    def test_downloads_missing_logos_once(self):
        client = FakeClient([{"name": "Banque A", "logo": "https://enablebanking.com/brands/FR/A"},
                             {"name": "Banque B", "logo": "https://cdn.enablebanking.com/b.svg"}])
        op = opener_for({"https://enablebanking.com/brands/FR/A": (b"\x89PNG..", "image/png"),
                         "https://cdn.enablebanking.com/b.svg": (b"<svg/>", "image/svg+xml; charset=utf-8")})
        self.assertEqual(logos.ensure(client, "FR", {"Banque A", "Banque B"}, self.dir, op), 2)
        self.assertTrue((self.dir / "banque-a.png").exists())
        self.assertTrue((self.dir / "banque-b.svg").exists())
        # already there: no bank-list call, no download
        self.assertEqual(logos.ensure(client, "FR", {"Banque A", "Banque B"}, self.dir, op), 0)
        self.assertEqual(client.calls, 1)

    def test_refuses_other_hosts_types_and_big_files(self):
        client = FakeClient([
            {"name": "Http", "logo": "http://enablebanking.com/x"},            # not https
            {"name": "Other", "logo": "https://evil.example/x.png"},           # other host
            {"name": "Lookalike", "logo": "https://enablebanking.com.evil.example/x"},
            {"name": "Html", "logo": "https://enablebanking.com/h"},           # not an image
            {"name": "Huge", "logo": "https://enablebanking.com/big"},         # too big
            {"name": "None"}])                                                 # no logo
        op = opener_for({"https://enablebanking.com/h": (b"<html>", "text/html"),
                         "https://enablebanking.com/big": (b"0" * (logos.MAX_BYTES + 1), "image/png")})
        banks = {"Http", "Other", "Lookalike", "Html", "Huge", "None"}
        self.assertEqual(logos.ensure(client, "FR", banks, self.dir, op), 0)
        self.assertEqual(sorted(op.seen), ["https://enablebanking.com/big", "https://enablebanking.com/h"])
        self.assertFalse(self.dir.exists() and any(self.dir.iterdir()))

    def test_network_error_is_not_fatal(self):
        client = FakeClient([{"name": "Banque A", "logo": "https://enablebanking.com/a"}])

        def down(req, timeout=None):
            raise OSError("down")
        self.assertEqual(logos.ensure(client, "FR", {"Banque A"}, self.dir, down), 0)


if __name__ == "__main__":
    unittest.main()
