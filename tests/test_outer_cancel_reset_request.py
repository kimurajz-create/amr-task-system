import unittest
from unittest.mock import MagicMock

from desktop_TaskDBManager import (
    TaskDBManager,
    interpret_vehicle_snapshot,
    should_request_ring_reset,
)


class OuterCancelResetDecisionTests(unittest.TestCase):
    def test_executing_task_requests_reset_for_the_selected_ring(self):
        self.assertTrue(should_request_ring_reset("Executing", "外環"))
        self.assertTrue(should_request_ring_reset("Executing", "內環"))
        self.assertFalse(should_request_ring_reset("Pending", "外環"))
        self.assertFalse(should_request_ring_reset("Pending", "內環"))
        self.assertFalse(should_request_ring_reset("Completed", "外環"))
        self.assertFalse(should_request_ring_reset("Executing", "其他"))

    def test_fresh_central_snapshot_keeps_the_vehicle_text(self):
        report = interpret_vehicle_snapshot(
            {
                "connected": True,
                "state_text": "Executing",
                "mission_text": "Waiting for new missions...",
                "age_seconds": 2,
            }
        )

        self.assertTrue(report["fresh"])
        self.assertTrue(report["connected"])
        self.assertEqual("Executing", report["state_text"])

    def test_stale_or_missing_snapshot_is_not_fresh(self):
        self.assertFalse(interpret_vehicle_snapshot(None)["fresh"])
        self.assertFalse(interpret_vehicle_snapshot({"age_seconds": 16, "connected": True})["fresh"])
        self.assertFalse(interpret_vehicle_snapshot({"connected": True})["fresh"])

    def test_central_disconnect_stays_fresh_but_not_connected(self):
        report = interpret_vehicle_snapshot(
            {"connected": False, "state_text": "", "mission_text": "", "age_seconds": 1}
        )

        self.assertTrue(report["fresh"])
        self.assertFalse(report["connected"])

    def test_room_heartbeat_stays_on_the_database_manager(self):
        self.assertTrue(callable(TaskDBManager.update_room_heartbeat))
        self.assertTrue(callable(TaskDBManager.get_ui_locations))
        self.assertTrue(callable(TaskDBManager.get_ui_missions))

    def test_status_lookup_returns_none_when_the_task_is_gone(self):
        manager = TaskDBManager.__new__(TaskDBManager)
        manager._execute_query = MagicMock(return_value=[])

        self.assertIsNone(manager.get_task_status(18))

    def test_insert_writes_one_pending_request(self):
        manager = TaskDBManager.__new__(TaskDBManager)
        manager.ensure_reset_request_table = MagicMock(return_value=True)
        manager._execute_query = MagicMock()

        manager.insert_reset_request(18, "OR05")

        query, params = manager._execute_query.call_args.args[:2]
        self.assertIn("INSERT INTO reset_requests", query)
        self.assertEqual((18, "OR05"), params)
        self.assertTrue(manager._execute_query.call_args.kwargs.get("commit"))

    def test_insert_stops_when_the_request_table_cannot_be_created(self):
        manager = TaskDBManager.__new__(TaskDBManager)
        manager.ensure_reset_request_table = MagicMock(return_value=False)
        manager._execute_query = MagicMock()

        with self.assertRaises(Exception):
            manager.insert_reset_request(18, "OR05")

        manager._execute_query.assert_not_called()


if __name__ == "__main__":
    unittest.main()
