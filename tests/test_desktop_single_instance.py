import os
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import desk_client_standalone_V3 as desk


class DesktopSingleInstanceTests(unittest.TestCase):
    def tearDown(self):
        desk._SINGLE_INSTANCE_HANDLE = None

    def test_non_windows_does_not_block_startup(self):
        with patch.object(desk.sys, "platform", "linux"):
            self.assertTrue(desk.acquire_single_instance(r"Local\AMR_Test"))

    def test_existing_mutex_refuses_a_second_instance(self):
        kernel32 = MagicMock()
        kernel32.CreateMutexW.return_value = 42

        with patch.object(desk.sys, "platform", "win32"), patch(
            "ctypes.WinDLL", return_value=kernel32
        ), patch("ctypes.get_last_error", return_value=183):
            acquired = desk.acquire_single_instance(desk.OPERATING_ROOM_INSTANCE_MUTEX)

        self.assertFalse(acquired)
        kernel32.CloseHandle.assert_called_once_with(42)
        self.assertIsNone(desk._SINGLE_INSTANCE_HANDLE)

    def test_first_instance_keeps_the_mutex_handle(self):
        kernel32 = MagicMock()
        kernel32.CreateMutexW.return_value = 7

        with patch.object(desk.sys, "platform", "win32"), patch(
            "ctypes.WinDLL", return_value=kernel32
        ), patch("ctypes.get_last_error", return_value=0):
            acquired = desk.acquire_single_instance(desk.OPERATING_ROOM_INSTANCE_MUTEX)

        self.assertTrue(acquired)
        self.assertEqual(7, desk._SINGLE_INSTANCE_HANDLE)
        kernel32.CloseHandle.assert_not_called()

    def test_duplicate_warning_does_not_build_a_qt_application(self):
        user32 = MagicMock()

        with patch("ctypes.WinDLL", return_value=user32), patch.object(
            desk.os, "_exit"
        ) as exit_process:
            desk.refuse_duplicate_instance("手術室軟體已經在執行，請勿重複開啟。")

        user32.MessageBoxW.assert_called_once_with(
            None,
            "手術室軟體已經在執行，請勿重複開啟。",
            "程式已在執行中",
            0x00050030,
        )
        exit_process.assert_called_once_with(0)


if __name__ == "__main__":
    unittest.main()
