import unittest
from unittest.mock import MagicMock, patch

import main


class SingleInstanceTests(unittest.TestCase):
    def tearDown(self):
        main._SINGLE_INSTANCE_HANDLE = None

    def test_non_windows_does_not_block_startup(self):
        with patch.object(main.sys, "platform", "linux"):
            self.assertTrue(main.acquire_single_instance(r"Local\AMR_Test"))

    def test_existing_mutex_refuses_a_second_instance(self):
        kernel32 = MagicMock()
        kernel32.CreateMutexW.return_value = 42

        with patch.object(main.sys, "platform", "win32"), patch(
            "ctypes.WinDLL", return_value=kernel32
        ), patch("ctypes.get_last_error", return_value=183):
            acquired = main.acquire_single_instance(r"Local\AMR_Task_System_OuterRing")

        self.assertFalse(acquired)
        kernel32.CloseHandle.assert_called_once_with(42)
        self.assertIsNone(main._SINGLE_INSTANCE_HANDLE)

    def test_first_instance_keeps_the_mutex_handle(self):
        kernel32 = MagicMock()
        kernel32.CreateMutexW.return_value = 7

        with patch.object(main.sys, "platform", "win32"), patch(
            "ctypes.WinDLL", return_value=kernel32
        ), patch("ctypes.get_last_error", return_value=0):
            acquired = main.acquire_single_instance(r"Local\AMR_Task_System_OuterRing")

        self.assertTrue(acquired)
        self.assertEqual(7, main._SINGLE_INSTANCE_HANDLE)
        kernel32.CloseHandle.assert_not_called()
        kernel32.CreateMutexW.assert_called_once_with(
            None, False, r"Local\AMR_Task_System_OuterRing"
        )

    def test_duplicate_warning_does_not_build_a_qt_application(self):
        user32 = MagicMock()

        with patch("ctypes.WinDLL", return_value=user32), patch.object(
            main.os, "_exit"
        ) as exit_process:
            main.refuse_duplicate_instance("外環機器人控制軟體已經在執行，請勿重複開啟。")

        user32.MessageBoxW.assert_called_once_with(
            None,
            "外環機器人控制軟體已經在執行，請勿重複開啟。",
            "程式已在執行中",
            0x00050030,
        )
        exit_process.assert_called_once_with(0)


if __name__ == "__main__":
    unittest.main()
