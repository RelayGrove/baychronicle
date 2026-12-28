from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from baychronicle.service import Service, ServiceError
from baychronicle.state import LocalState


class AlertFleet:
    def __init__(self, alerts):
        self.alerts = alerts

    def get(self, route):
        return {"response": {route: self.alerts}}


class StateTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / "local-state"

    def test_reservations_are_atomic_across_connections(self):
        def attempt(number):
            state = LocalState(self.directory, caller_limit=4, account_limit=6)
            try:
                return state.reserve(f"caller-{number % 2}", "recent_alerts")
            except ServiceError as error:
                self.assertIn(str(error), {"caller_request_limit", "account_request_limit"})
                return None

        with ThreadPoolExecutor(max_workers=12) as pool:
            accepted = [item for item in pool.map(attempt, range(20)) if item is not None]
        self.assertEqual(len(set(accepted)), 6)
        usage = LocalState(self.directory).usage()
        self.assertEqual(usage["request_attempts"], 6)
        self.assertTrue(all(row["outcome"] == "reserved" for row in usage["breakdown"]))
        self.assertTrue(all(row["request_attempts"] <= 4 for row in usage["breakdown"]))

    def test_compare_is_optional_and_reuses_a_private_baseline(self):
        original = {"name": "sample", "time": "2026-01-01T00:01:00Z", "user_text": "private alert text"}
        recurrence = {**original, "time": "2026-01-01T00:02:00Z"}
        fleet = AlertFleet([original])
        state = LocalState(self.directory)
        service = Service(fleet, "fixture", 1, state=state, vehicle_key="test-vehicle")

        self.assertNotIn("comparison", service.recent_alerts()["result"])
        self.assertFalse(self.directory.exists())
        first = service.recent_alerts(compare=True)
        self.assertEqual(first["result"]["comparison"]["status"], "baseline_created")
        self.assertIsNone(first["result"]["comparison"]["newly_observed"])
        fleet.alerts = [recurrence, recurrence, original, {"name": "missing-time"}]
        result = service.recent_alerts(compare=True)["result"]["comparison"]
        self.assertEqual(result["status"], "compared")
        self.assertEqual(result["baseline_fetched_at"], first["fetched_at"])
        self.assertEqual(result["newly_observed"], [recurrence])
        self.assertEqual(result["unidentifiable_count"], 1)
        self.assertEqual(service.recent_alerts(compare=True)["result"]["comparison"]["newly_observed"], [])
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)
        database = self.directory / "state.sqlite3"
        self.assertEqual(database.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(b"private alert text", database.read_bytes())

    def test_stale_comparison_cannot_replace_newer_baseline(self):
        state = LocalState(self.directory)
        row = {"name": "test", "time": "sample-time"}
        state.compare_alerts("vehicle", "2026-01-02", True, [row])
        stale = state.compare_alerts("vehicle", "2026-01-01", False, [])
        self.assertEqual(stale["status"], "superseded")
        latest = state.compare_alerts("vehicle", "2026-01-03", False, [row])
        self.assertTrue(latest["baseline_truncated"])
        self.assertEqual(latest["newly_observed"], [])
