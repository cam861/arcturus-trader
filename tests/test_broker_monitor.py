"""Worker recovery and operator control without a database or IBKR login."""

from unittest import TestCase
from unittest.mock import Mock, patch

from trader import worker


class MonitorTest(TestCase):
    def setUp(self):
        self.db = self.enterContext(patch.object(worker, "db"))
        self.paper = self.enterContext(patch.object(worker, "paper"))
        self.paper.can_disconnect.return_value = True

    def test_idle_retry_backoff_disconnect_and_mismatch(self):
        attempts = []
        clock = self.enterContext(patch.object(worker, "time"))
        clock.monotonic.return_value = 0

        def step(_):
            clock.monotonic.return_value += 0.5

        clock.sleep.side_effect = step
        self.db.control.side_effect = [
            {"epoch": epoch, "broker_status": status, "refresh_requested": False}
            for epoch, status, steps in [
                (1, "reconnecting", 200),
                (2, "disconnected", 100),
                (3, "connecting", 1),
                (3, "error", 100),
            ]
            for _ in range(steps)
        ]
        with patch.object(worker, "observe", side_effect=lambda *_: attempts.append(
            clock.monotonic.return_value
        )), self.assertRaises(StopIteration):
            worker.monitor("DU1234567")
        self.assertEqual(attempts, [0.5, 1.5, 3.5, 7.5, 15.5, 31.5, 61.5, 91.5, 150.5])

    def test_disconnect_supersedes_inflight_observation(self):
        self.db.control.return_value = {"epoch": 2}
        with patch.object(worker.broker, "gateway", Mock()), patch.object(worker, "operation"):
            self.assertFalse(worker.observe("DU1234567", 1))
        self.db.connect.return_value.__enter__.return_value.execute.assert_not_called()
        self.paper.reconcile.assert_not_called()

    def test_incident_stops_entries_and_clears_broker_values(self):
        self.db.control.return_value = {"epoch": 1, "broker_error": None}
        worker.offline(1, "Gateway unavailable.")
        self.paper.stop.assert_called_once()
        sql, params = self.db.connect.return_value.__enter__.return_value.execute.call_args.args
        self.assertIn("broker=NULL", sql)
        self.assertIn("fx=NULL", sql)
        self.assertEqual(params[0], "reconnecting")
