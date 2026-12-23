"""The interrupt test of the runner copes with a slow or a stuck child."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import threading
import unittest
from collections.abc import Callable
from unittest import mock

NAME = (
    "tests.test_run_tests.DeadlineTest."
    "test_interrupt_cancels_running_and_queued_modules"
)
BUSY_SECONDS = 6.0
WAIT = "tests.test_run_tests.INTERRUPT_WAIT"
SHORT_WAIT = 2.0
LIMIT_SECONDS = 120.0
REAL_SEND = subprocess.Popen.send_signal

Sender = Callable[[subprocess.Popen[bytes], int], None]


def resume(pid: int) -> None:
    """Let a stopped process run again when it exists.

    Args:
        pid: The process to continue.
    """
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGCONT)


class InterruptWaitTest(unittest.TestCase):
    """The interrupt test gives the right result under a simulated load."""

    def setUp(self) -> None:
        self.pids: list[int] = []
        self.timers: list[threading.Timer] = []

    def tearDown(self) -> None:
        for timer in self.timers:
            timer.cancel()
            timer.join()

    def run_with(self, sender: Sender) -> unittest.TestResult:
        """Run the interrupt test with a replacement for ``send_signal``.

        Args:
            sender: The replacement that the interrupt test calls.

        Returns:
            The result of the interrupt test.
        """
        suite = unittest.defaultTestLoader.loadTestsFromName(NAME)
        result = unittest.TestResult()
        with mock.patch.object(subprocess.Popen, "send_signal", sender):
            worker = threading.Thread(
                target=suite.run, args=(result,), daemon=True
            )
            worker.start()
            worker.join(LIMIT_SECONDS)
            stuck = worker.is_alive()
            if stuck:
                for pid in self.pids:
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(pid, signal.SIGKILL)
                worker.join(10)
        self.assertFalse(stuck, "the interrupt test did not end")
        return result

    def stopping(self, pause: float | None) -> Sender:
        """Make a sender that stops the child at the interrupt.

        Args:
            pause: Seconds until the child runs again, or None to keep
                the child stopped.

        Returns:
            The replacement for ``send_signal``.
        """

        def send(process: subprocess.Popen[bytes], sig: int) -> None:
            if sig == signal.SIGINT:
                os.kill(process.pid, signal.SIGSTOP)
                self.pids.append(process.pid)
                if pause is not None:
                    timer = threading.Timer(pause, resume, (process.pid,))
                    self.timers.append(timer)
                    timer.start()
            REAL_SEND(process, sig)

        return send

    def test_slow_child_after_the_interrupt_gives_success(self) -> None:
        result = self.run_with(self.stopping(BUSY_SECONDS))
        self.assertTrue(
            result.wasSuccessful(), result.errors + result.failures
        )

    def test_stuck_child_ends_the_test_with_an_error(self) -> None:
        with mock.patch(WAIT, SHORT_WAIT):
            result = self.run_with(self.stopping(None))
        self.assertFalse(result.wasSuccessful())

    def test_missing_interrupt_gives_a_bad_result(self) -> None:
        def drop(process: subprocess.Popen[bytes], sig: int) -> None:
            if sig != signal.SIGINT:
                REAL_SEND(process, sig)

        with mock.patch(WAIT, SHORT_WAIT):
            result = self.run_with(drop)
        self.assertFalse(result.wasSuccessful())
        self.assertEqual(result.testsRun, 1)


if __name__ == "__main__":
    unittest.main()
