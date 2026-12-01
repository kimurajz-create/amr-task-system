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


if __name__ == "__main__":
    unittest.main()
