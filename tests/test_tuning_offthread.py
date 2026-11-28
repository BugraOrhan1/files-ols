"""The window must not wait for a stalled library disk."""

import logging
import queue
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning.diagnostics import app_logger, close_logger, flush_logger  # noqa: E402
from ols_platform.tuning.offthread import OffThread, stall_text  # noqa: E402


class OffThreadTests(unittest.TestCase):
    def test_one_read_at_a_time_and_waiting_time_is_known(self):
        posted: queue.Queue = queue.Queue()
        reader = OffThread(lambda done, result, error: posted.put((done, result, error)))
        release = threading.Event()
        started = time.monotonic()
        self.assertTrue(reader.submit(lambda: release.wait(10) and "status", lambda r, e: None))
        self.assertLess(time.monotonic() - started, 1)  # the caller did not wait for the disk
        self.assertFalse(reader.submit(lambda: "tweede", lambda r, e: None))  # no pile-up of stuck threads
        time.sleep(0.05)
        self.assertGreater(reader.waiting(), 0)
        release.set()
        _done, result, error = posted.get(timeout=5)
        self.assertEqual((result, error), ("status", None))
        self.assertEqual(reader.waiting(), 0)
        self.assertTrue(reader.submit(lambda: 1 / 0, lambda r, e: None))
        self.assertIsInstance(posted.get(timeout=5)[2], ZeroDivisionError)

    def test_inline_for_tests(self):
        got = []
        reader = OffThread(lambda done, result, error: done(result, error), inline=True)
        reader.submit(lambda: 5, lambda r, e: got.append(r))
        self.assertEqual(got, [5])

    def test_stall_is_reported_only_after_a_while(self):
        self.assertEqual(stall_text(3), "")
        self.assertIn("al 20 s", stall_text(20))
        self.assertIn("al 7 min", stall_text(7 * 60 + 5))


class BackgroundLogTests(unittest.TestCase):
    def test_lines_are_written_by_a_thread_and_flushed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "store"
            log = app_logger(root, background=True)
            log.info("Origineel geopend: %s", "a.bin")
            self.assertTrue(flush_logger(log))
            self.assertIn("Origineel geopend: a.bin", (root / "app.log").read_text(encoding="utf-8"))
            close_logger(log)
            self.assertFalse(log.handlers)

    def test_closing_does_not_wait_for_a_stuck_writer(self):
        class Stuck(logging.Handler):
            def __init__(self):
                super().__init__()
                self.gate = threading.Event()

            def emit(self, record):
                self.gate.wait(10)

        with tempfile.TemporaryDirectory() as tmp:
            log = app_logger(Path(tmp) / "store", background=True)
            stuck = Stuck()
            log._ols_listener.handlers = (stuck,)
            log.info("regel")
            started = time.monotonic()
            self.assertFalse(flush_logger(log, timeout=0.2))
            close_logger(log)
            self.assertLess(time.monotonic() - started, 4)
            stuck.gate.set()


class CrashLogTests(unittest.TestCase):
    def test_clean_exit_lines_tell_a_real_crash_from_windows_noise(self):
        from ols_platform.tuning.app import previous_session_ended_cleanly, quiet_native_faults

        old = "--- start 1.0.0 ---\nWindows fatal exception: code 0x80040155\n"
        self.assertTrue(previous_session_ended_cleanly(old))  # older logs are not judged
        clean = "--- start 1.0.0 x ---\n--- netjes afgesloten x ---\n"
        self.assertTrue(previous_session_ended_cleanly(clean))
        self.assertFalse(previous_session_ended_cleanly(clean + "\n--- start 1.0.0 y ---\n"))
        import faulthandler

        before = faulthandler.is_enabled()
        with quiet_native_faults():  # no crash file set: leaves faulthandler alone
            self.assertEqual(faulthandler.is_enabled(), before)
        self.assertEqual(faulthandler.is_enabled(), before)


if __name__ == "__main__":
    unittest.main()

