import types
import unittest
from datetime import datetime, timedelta

from main import MainWindow


class _FakeTimer:
    def __init__(self):
        self.active = False
        self.started_ms = None
        self.start_count = 0

    def isActive(self):
        return self.active

    def start(self, milliseconds):
        self.active = True
        self.started_ms = milliseconds
        self.start_count += 1

    def stop(self):
        self.active = False


class ConnectionLogThresholdTests(unittest.TestCase):
    def _build_fake_window(self):
        fake = types.SimpleNamespace(
            lines=[],
            _connection_log_connected=None,
            _connection_disconnect_at=None,
            _connection_disconnect_note="",
            _connection_disconnect_logged=False,
            _connection_log_timer=_FakeTimer(),
        )
        fake._append_connection_log = (
            lambda event, note="", when=None: fake.lines.append((event, note, when))
        )
        fake._record_connection_status_transition = (
            lambda connected: MainWindow._record_connection_status_transition(
                fake, connected
            )
        )
        fake._begin_connection_disconnect_log = (
            lambda note: MainWindow._begin_connection_disconnect_log(fake, note)
        )
        fake._commit_connection_disconnect_log = (
            lambda: MainWindow._commit_connection_disconnect_log(fake)
        )
        fake._finish_connection_disconnect_log = (
            lambda: MainWindow._finish_connection_disconnect_log(fake)
        )
        return fake

    def test_blink_shorter_than_five_seconds_is_not_logged(self):
        fake = self._build_fake_window()
        fake._record_connection_status_transition(True)
        fake._record_connection_status_transition(False)
        fake._record_connection_status_transition(False)

        self.assertEqual(fake._connection_log_timer.started_ms, 5000)
        self.assertEqual(fake._connection_log_timer.start_count, 1)
        self.assertEqual(fake.lines, [])

        fake._record_connection_status_transition(True)

        self.assertFalse(fake._connection_log_timer.isActive())
        self.assertEqual(fake.lines, [])

    def test_disconnect_is_logged_only_after_five_seconds(self):
        fake = self._build_fake_window()
        fake._record_connection_status_transition(True)
        fake._record_connection_status_transition(False)
        disconnected_at = datetime.now() - timedelta(seconds=8)
        fake._connection_disconnect_at = disconnected_at

        fake._commit_connection_disconnect_log()
        fake._record_connection_status_transition(True)

        self.assertEqual(fake.lines[0][0], "DISCONNECT")
        self.assertEqual(fake.lines[0][1], "")
        self.assertEqual(fake.lines[0][2], disconnected_at)
        self.assertEqual(fake.lines[1][0], "RECONNECT")
        duration_sec = int(fake.lines[1][1].split("=", 1)[1])
        self.assertGreaterEqual(duration_sec, 5)
        self.assertFalse(fake._connection_disconnect_logged)

    def test_initial_offline_waits_five_seconds(self):
        fake = self._build_fake_window()
        fake._record_connection_status_transition(False)
        self.assertEqual(fake.lines, [])
        self.assertEqual(fake._connection_log_timer.started_ms, 5000)

        fake._commit_connection_disconnect_log()

        self.assertEqual(
            fake.lines,
            [("DISCONNECT", "note=initial_offline", fake._connection_disconnect_at)],
        )

        fake._record_connection_status_transition(True)
        self.assertEqual(fake.lines[1][0], "RECONNECT")


if __name__ == "__main__":
    unittest.main()
