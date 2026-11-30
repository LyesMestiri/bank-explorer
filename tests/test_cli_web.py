"""The web command never listens beyond 127.0.0.1 outside the Docker image."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bank_explorer import cli, store

try:
    import uvicorn  # noqa: F401
except ModuleNotFoundError:
    raise unittest.SkipTest("web extra not installed")


class WebBindTest(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp())
        store.connect(self.data / "bank-explorer.db").close()

    def test_container_flag_refused_outside_the_image(self):
        env = {k: v for k, v in os.environ.items() if k != "BANK_EXPLORER_IN_CONTAINER"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("uvicorn.run") as run:
            self.assertEqual(cli.main(["web", "--data-dir", str(self.data), "--container"]), 1)
            run.assert_not_called()

    def test_default_bind_is_loopback(self):
        with mock.patch("uvicorn.run") as run:
            self.assertEqual(cli.main(["web", "--data-dir", str(self.data)]), 0)
        self.assertEqual(run.call_args.kwargs["host"], "127.0.0.1")

    def test_container_bind_inside_the_image(self):
        with mock.patch.dict(os.environ, {"BANK_EXPLORER_IN_CONTAINER": "1"}), \
                mock.patch("uvicorn.run") as run:
            self.assertEqual(cli.main(["web", "--data-dir", str(self.data), "--container"]), 0)
        self.assertEqual(run.call_args.kwargs["host"], "0.0.0.0")


if __name__ == "__main__":
    unittest.main()
