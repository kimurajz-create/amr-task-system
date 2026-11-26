import types
import unittest
from unittest.mock import MagicMock, patch

from TaskDBManager import TaskDBManager
from main import MainWindow


class ResetRequestStoreTests(unittest.TestCase):
    def test_pending_request_returns_oldest_row(self):
        manager = TaskDBManager.__new__(TaskDBManager)
        manager._execute_query = MagicMock(
            return_value=[{"id": 3, "task_id": 18, "room_id": "OR05"}]
        )

        request = manager.get_pending_reset_request()

        self.assertEqual(3, request["id"])
        query = manager._execute_query.call_args.args[0]
        self.assertIn("status = 'pending'", query)
        self.assertIn("ORDER BY id ASC", query)

    def test_claim_only_updates_a_pending_row(self):
        manager = TaskDBManager.__new__(TaskDBManager)
        manager._execute_query = MagicMock(return_value=[{"id": 3}])

        claimed = manager.claim_reset_request(3)

        self.assertTrue(claimed)
        query, params = manager._execute_query.call_args.args[:2]
        self.assertIn("status = 'processing'", query)
        self.assertIn("status = 'pending'", query)
        self.assertEqual((3,), params)
        self.assertTrue(manager._execute_query.call_args.kwargs.get("commit"))

    def test_claim_returns_false_when_another_console_took_it(self):
        manager = TaskDBManager.__new__(TaskDBManager)
        manager._execute_query = MagicMock(return_value=[])

        self.assertFalse(manager.claim_reset_request(3))

    def test_finish_rejects_unknown_status(self):
        manager = TaskDBManager.__new__(TaskDBManager)
        manager._execute_query = MagicMock()

        with self.assertRaises(ValueError):
            manager.finish_reset_request(3, "pending")

        manager._execute_query.assert_not_called()


class VehicleStatusSnapshotTests(unittest.TestCase):
    def test_changed_status_is_written_and_repeat_is_skipped(self):
        manager = TaskDBManager.__new__(TaskDBManager)
        manager.ensure_vehicle_status_snapshot_table = MagicMock()
        manager._execute_query = MagicMock()

        wrote = manager.publish_vehicle_status_snapshot(True, "Ready", "Waiting", min_interval_seconds=30)
        skipped = manager.publish_vehicle_status_snapshot(True, "Ready", "Waiting", min_interval_seconds=30)
        changed = manager.publish_vehicle_status_snapshot(False, "", "", min_interval_seconds=30)

        self.assertTrue(wrote)
        self.assertFalse(skipped)
        self.assertTrue(changed)
        self.assertEqual(2, manager._execute_query.call_count)
        query, params = manager._execute_query.call_args.args[:2]
        self.assertIn("vehicle_status_snapshot", query)
        self.assertEqual((False, "", ""), params)


class ResetRequestDispatchTests(unittest.TestCase):
    def _build_window(self):
        fake = types.SimpleNamespace(
            _reset_in_progress=False,
            notices=[],
        )
        fake.task_db_manager = MagicMock()
        fake.add_notification_item = lambda kind, message: fake.notices.append(
            (kind, message)
        )
        fake.on_reset_status_clicked = MagicMock(return_value=True)
        return fake

    def test_empty_poll_does_not_reset(self):
        fake = self._build_window()

        MainWindow._apply_reset_request_snapshot(fake, None)

        fake.on_reset_status_clicked.assert_not_called()
        fake.task_db_manager.claim_reset_request.assert_not_called()

    def test_executing_cancel_request_runs_the_existing_reset(self):
        fake = self._build_window()
        fake.task_db_manager.claim_reset_request.return_value = True

        MainWindow._apply_reset_request_snapshot(
            fake,
            {"id": 9, "task_id": 18, "room_id": "OR05"},
        )

        fake.task_db_manager.claim_reset_request.assert_called_once_with(9)
        fake.on_reset_status_clicked.assert_called_once_with()
        fake.task_db_manager.finish_reset_request.assert_called_once_with(9, "done")
        self.assertEqual("警告", fake.notices[0][0])
        self.assertIn("OR05", fake.notices[0][1])
        self.assertIn("18", fake.notices[0][1])
        self.assertEqual("完成", fake.notices[1][0])

    def test_failed_reset_is_not_left_pending(self):
        fake = self._build_window()
        fake.task_db_manager.claim_reset_request.return_value = True
        fake.on_reset_status_clicked.return_value = False

        MainWindow._apply_reset_request_snapshot(
            fake,
            {"id": 9, "task_id": 18, "room_id": "OR05"},
        )

        fake.task_db_manager.finish_reset_request.assert_called_once_with(9, "failed")
        self.assertEqual("錯誤", fake.notices[1][0])

    def test_unclaimed_request_does_not_reset(self):
        fake = self._build_window()
        fake.task_db_manager.claim_reset_request.return_value = False

        MainWindow._apply_reset_request_snapshot(
            fake,
            {"id": 9, "task_id": 18, "room_id": "OR05"},
        )

        fake.on_reset_status_clicked.assert_not_called()
        fake.task_db_manager.finish_reset_request.assert_not_called()

    def test_poll_waits_while_a_reset_is_already_running(self):
        fake = self._build_window()
        fake._reset_in_progress = True
        fake._start_guarded_worker = MagicMock()

        started = MainWindow.schedule_reset_request_poll(fake)

        self.assertFalse(started)
        fake._start_guarded_worker.assert_not_called()

    @patch("main.functions.get_auth_headers", return_value={})
    def test_reset_button_still_restarts_the_scheduler(self, _headers):
        fake = self._build_window()
        fake.task_thread = None
        fake.on_stop_mission_clicked = MagicMock()
        fake.on_map_location_clicked = MagicMock()

        with patch.dict("sys.modules", {"reset_all": types.SimpleNamespace(
            API_URL="",
            HEADERS={},
            reset_mir_complete=lambda: True,
        )}):
            reset_ok = MainWindow.on_reset_status_clicked(fake)

        self.assertTrue(reset_ok)
        self.assertFalse(fake._reset_in_progress)
        fake.on_stop_mission_clicked.assert_called_once_with()
        fake.on_map_location_clicked.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
