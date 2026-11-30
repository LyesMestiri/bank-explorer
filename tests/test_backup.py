"""Database backups: fictitious database only."""
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from bank_explorer import cli, store
from bank_explorer.services import backup, runs
from tests.test_auth import make_config


class BackupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "data" / "bank-explorer.db"
        conn = store.connect(self.db)
        conn.execute("INSERT INTO accounts (alias, bank) VALUES ('demo', 'Banque Demo')")
        conn.commit()
        self.conn = conn  # left open: a backup must work while the app holds the database
        self.dest = self.tmp / "backups"

    def test_copy_is_consistent_and_private(self):
        path = backup.backup(self.db, self.dest)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.dest.stat().st_mode & 0o777, 0o700)
        copy = sqlite3.connect(path)
        self.assertEqual(copy.execute("SELECT alias FROM accounts").fetchall(), [("demo",)])
        self.assertEqual(list(self.dest.glob(".*.tmp")), [])

    def test_rotation_keeps_the_newest_and_ignores_other_files(self):
        (self.dest).mkdir()
        (self.dest / "notes.txt").write_text("not a backup")
        start = datetime(2026, 11, 1, 3, 0)
        for day in range(5):
            backup.backup(self.db, self.dest, keep=3, now=start + timedelta(days=day))
        names = [p.name for p in backup.existing(self.dest)]
        self.assertEqual(names, ["bank-explorer-20261103-030000.db", "bank-explorer-20261104-030000.db",
                                 "bank-explorer-20261105-030000.db"])
        self.assertTrue((self.dest / "notes.txt").exists())
        self.assertEqual(backup.last_date(self.dest), "20261105")

    def test_errors(self):
        with self.assertRaises(backup.BackupError):
            backup.backup(self.tmp / "missing.db", self.dest)
        with self.assertRaises(backup.BackupError):
            backup.backup(self.db, self.dest, keep=0)

    def test_cli(self):
        self.assertEqual(cli.main(["backup", "--data-dir", str(self.db.parent), "--keep", "2"]), 0)
        self.assertEqual(len(backup.existing(self.db.parent / "backups")), 1)


class NightlyBackupTest(unittest.TestCase):
    def test_once_a_day_after_three(self):
        tmp = Path(tempfile.mkdtemp())
        cfg = make_config(tmp)
        store.connect(cfg.db_path).close()
        sched = runs.Scheduler(cfg, client=None)
        self.assertFalse(sched.backup_tick(datetime(2026, 11, 30, 2, 59)))
        self.assertTrue(sched.backup_tick(datetime(2026, 11, 30, 3, 1)))
        self.assertFalse(sched.backup_tick(datetime(2026, 11, 30, 23, 0)))
        self.assertTrue(sched.backup_tick(datetime(2026, 12, 1, 14, 0)))  # missed at 3:00: caught up
        self.assertEqual(len(backup.existing(cfg.data_dir / "backups")), 2)


if __name__ == "__main__":
    unittest.main()
