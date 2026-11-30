"""Run log and daily schedule: fictitious accounts and a fake API client."""
import re
import tempfile
import time
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bank_explorer import store
from bank_explorer.api import ApiError
from bank_explorer.services import auth, runs
from tests.test_auth import FakeClient, account, make_config


class SyncClient(FakeClient):
    fail = False

    def balances(self, uid):
        if self.fail:
            raise ApiError(500, "fictitious failure")
        return [{"balance_type": "CLBD", "reference_date": "2026-11-01",
                 "balance_amount": {"amount": "10.00", "currency": "EUR"}}]

    def transactions(self, uid, date_from, date_to=None):
        return [{"entry_reference": f"{uid}-1", "booking_date": "2026-11-02", "status": "BOOK",
                 "credit_debit_indicator": "DBIT",
                 "transaction_amount": {"amount": "1.50", "currency": "EUR"},
                 "remittance_information": ["CAFE FICTIF"]}]


def linked(tmp: Path):
    cfg = make_config(tmp)
    client = SyncClient([account("u1", "FR76...1111"), account("u2", "FR76...2222")])
    auth.start(cfg, client, "Banque Demo")
    auth.finish(cfg, client, "c", client.started[-1][2])
    return cfg, client


class DueTest(unittest.TestCase):
    def utc(self, local: datetime) -> str:
        return local.astimezone(timezone.utc).isoformat(timespec="seconds")

    def test_due(self):
        now = datetime(2026, 11, 30, 21, 0)
        self.assertFalse(runs.due(None, None, now))  # off
        self.assertFalse(runs.due("22:00", None, now))  # not yet
        self.assertTrue(runs.due("20:00", None, now))  # never synced
        self.assertTrue(runs.due("20:00", self.utc(datetime(2026, 11, 30, 9, 0)), now))  # morning CLI run
        self.assertFalse(runs.due("20:00", self.utc(datetime(2026, 11, 30, 20, 1)), now))  # done today
        # Machine asleep at 20:00, wakes the next morning: yesterday's run is not redone
        # before today's time.
        self.assertFalse(runs.due("20:00", self.utc(datetime(2026, 11, 29, 20, 1)),
                                  datetime(2026, 11, 30, 8, 0)))


class RunLogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg, self.client = linked(self.tmp)

    def log(self):
        return runs.recent(store.connect(self.cfg.db_path))

    def test_run_is_logged_with_counts_only(self):
        report = runs.run_sync(self.cfg, self.client, "cli")
        self.assertEqual(report.errors, 0)
        (r,) = self.log()
        self.assertEqual((r.trigger, r.accounts, r.new_operations, r.errors), ("cli", 2, 2, 0))
        self.assertFalse(r.running)
        self.assertNotIn("CAFE", r.detail)
        self.assertNotIn("10.00", r.detail)

    def test_api_errors_are_counted(self):
        self.client.fail = True
        runs.run_sync(self.cfg, self.client, "manual")
        (r,) = self.log()
        self.assertEqual(r.errors, 2)
        self.assertIn("API error 500", r.detail)
        self.assertNotIn("fictitious failure", r.detail)

    def test_one_sync_at_a_time(self):
        with runs._lock:
            with self.assertRaises(runs.Busy):
                runs.run_sync(self.cfg, self.client, "manual")
            self.assertFalse(runs.start_in_background(self.cfg, self.client))

    def test_scheduler_tick(self):
        sched = runs.Scheduler(self.cfg, self.client)
        self.assertFalse(sched.tick())  # no time set
        conn = store.connect(self.cfg.db_path)
        runs.set_sync_time(conn, "00:00")
        with self.assertRaises(ValueError):
            runs.set_sync_time(conn, "25:00")
        self.assertTrue(sched.tick(datetime.now()))
        self.assertFalse(sched.tick(datetime.now()))  # already done today
        self.assertEqual([r.trigger for r in self.log()], ["schedule"])

    def test_interrupted_run(self):
        conn = store.connect(self.cfg.db_path)
        old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(timespec="seconds")
        conn.execute("INSERT INTO sync_runs (started_at, trigger) VALUES (?, 'schedule')", (old,))
        conn.commit()
        (r,) = self.log()
        self.assertTrue(r.interrupted)
        self.assertFalse(r.running)


try:
    from fastapi.testclient import TestClient

    from bank_explorer.web import create_app
    from bank_explorer.web.setup import SetupOptions
except ModuleNotFoundError:
    TestClient = None


@unittest.skipIf(TestClient is None, "web extra not installed")
class SyncPagesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg, self.api = linked(self.tmp)
        opts = SetupOptions(self.cfg, self.tmp / "cfg" / "config.toml", self.api, scheduler_active=True)
        self.client = TestClient(create_app(self.cfg.db_path, setup=opts), base_url="http://127.0.0.1")
        self.token = re.search(r'name="token" value="([^"]+)"', self.client.get("/setup").text).group(1)

    def post(self, path, **fields):
        return self.client.post(path, content=urllib.parse.urlencode({"token": self.token, **fields}),
                                headers={"Content-Type": "application/x-www-form-urlencoded"},
                                follow_redirects=False)

    def test_schedule_on_and_off(self):
        self.assertEqual(self.post("/setup/schedule", enabled="1", time="07:30").status_code, 303)
        self.assertIn('value="07:30"', self.client.get("/setup").text)
        self.assertEqual(runs.get_setting(store.connect(self.cfg.db_path), "sync_time"), "07:30")
        self.post("/setup/schedule", time="07:30")  # checkbox unticked
        self.assertIsNone(runs.get_setting(store.connect(self.cfg.db_path), "sync_time"))
        self.assertEqual(self.post("/setup/schedule", enabled="1", time="7h").status_code, 400)

    def test_sync_now_then_log(self):
        r = self.post("/setup/sync-now")
        self.assertIn('hx-get="/setup/runs"', r.text)  # keeps polling while it runs
        for _ in range(50):
            page = self.client.get("/setup/runs").text
            if "OK" in page:
                break
            time.sleep(0.05)
        self.assertIn("bouton", page)
        self.assertIn(">OK<", page.replace(" ", "").replace("\n", ""))
        self.assertNotIn('hx-get="/setup/runs"', page)  # finished: polling stops

    def test_dashboard_warns_after_failed_sync(self):
        self.api.fail = True
        runs.run_sync(self.cfg, self.api, "schedule")
        self.assertIn("erreur(s)", self.client.get("/").text)


if __name__ == "__main__":
    unittest.main()
