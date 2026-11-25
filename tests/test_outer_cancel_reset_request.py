import unittest
from unittest.mock import MagicMock

from desktop_TaskDBManager import (
    TaskDBManager,
    should_request_outer_ring_reset,
)


class OuterCancelResetDecisionTests(unittest.TestCase):
    def test_only_outer_ring_executing_task_requests_a_reset(self):
        self.assertTrue(should_request_outer_ring_reset("Executing", "外環"))
        self.assertFalse(should_request_outer_ring_reset("Pending", "外環"))
        self.assertFalse(should_request_outer_ring_reset("Executing", "內環"))
        self.assertFalse(should_request_outer_ring_reset("Completed", "外環"))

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
