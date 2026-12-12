"""Accept a refused group signal only for a process group that has ended."""

from __future__ import annotations

import contextlib
import errno
import os
import signal
import subprocess
import sys
import time
import unittest
from collections.abc import Generator
from types import SimpleNamespace
from unittest import mock

from tools import process_quiescence, test_process

READ_INPUT = "import sys; sys.stdin.read()"
OTHER = 999_999
REFUSED = PermissionError(errno.EPERM, "Operation not permitted")


def _await_exit(process: subprocess.Popen[bytes]) -> None:
    """Wait until a child exits, and do not reap it.

    Args:
        process: The child to watch.

    Raises:
        AssertionError: If the child runs for more than five seconds.
    """
    until = time.monotonic() + 5
    while time.monotonic() < until:
        exited = os.waitid(
            os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT
        )
        if exited is not None:
            return
        time.sleep(0.01)
    raise AssertionError(f"pid {process.pid} did not exit")


def _exited_leader() -> subprocess.Popen[bytes]:
    """Start a group leader and wait until it exits.

    Returns:
        The exited leader, which the caller must reap.
    """
    process = subprocess.Popen(
        [sys.executable, "-c", "pass"], start_new_session=True
    )
    _await_exit(process)
    return process


def _waiting_leader() -> subprocess.Popen[bytes]:
    """Start a group leader that exits when its input closes.

    Returns:
        The leader of a new process group in this session.
    """
    return subprocess.Popen(
        [sys.executable, "-c", READ_INPUT],
        stdin=subprocess.PIPE,
        process_group=0,
    )


def _close_input(process: subprocess.Popen[bytes]) -> None:
    """Close the input of a child, so that the child exits.

    Args:
        process: A child that reads its input until the end.
    """
    if process.stdin is not None:
        process.stdin.close()


@contextlib.contextmanager
def _fakes(
    members: tuple[int, ...] | Exception, running: frozenset[int]
) -> Generator[mock.Mock]:
    """Refuse the group signal and give a fake member list.

    Args:
        members: The fake member list, or the error that the list raises.
        running: The PIDs that have not ended.

    Yields:
        The fake group signal.
    """
    signal_group = mock.Mock(side_effect=REFUSED)

    def listing(pgid: int) -> tuple[int, ...]:
        if isinstance(members, Exception):
            raise members
        return members

    def ended(pid: int) -> bool:
        return pid not in running

    with (
        mock.patch.object(test_process.os, "killpg", signal_group),
        mock.patch.object(process_quiescence, "group_members", listing),
        mock.patch.object(process_quiescence, "member_ended", ended),
    ):
        yield signal_group


class RefusedSignalTests(unittest.TestCase):
    """Accept a refused group signal only for a group that has ended."""

    def test_ended_group_is_accepted(self) -> None:
        process = _exited_leader()
        try:
            with (
                _fakes((process.pid, OTHER), frozenset()) as signal_group,
                mock.patch.object(test_process, "CLEANUP_SECONDS", 1),
            ):
                test_process._contain(process)
            signal_group.assert_called_once_with(process.pid, signal.SIGKILL)
            self.assertEqual(process.returncode, 0)
        finally:
            process.wait(timeout=5)

    def test_running_member_keeps_the_error(self) -> None:
        process = _exited_leader()
        try:
            with (
                _fakes((process.pid, OTHER), frozenset({OTHER})),
                self.assertRaises(PermissionError) as raised,
            ):
                test_process._contain(process)
            self.assertIs(raised.exception, REFUSED)
            self.assertIsNone(process.returncode)
        finally:
            process.wait(timeout=5)

    def test_missing_proof_keeps_the_error(self) -> None:
        process = _exited_leader()
        pid = process.pid
        proofs: tuple[tuple[tuple[int, ...], frozenset[int]], ...] = (
            ((pid, OTHER), frozenset({pid})),
            ((OTHER,), frozenset()),
            ((), frozenset()),
        )
        try:
            for members, running in proofs:
                with (
                    self.subTest(members=members, running=running),
                    _fakes(members, running),
                    self.assertRaises(PermissionError) as raised,
                ):
                    test_process._contain(process)
                self.assertIs(raised.exception, REFUSED)
                self.assertIsNone(process.returncode)
        finally:
            process.wait(timeout=5)

    def test_unreadable_group_keeps_the_error(self) -> None:
        process = _exited_leader()
        try:
            with (
                _fakes(OSError("injected listing failure"), frozenset()),
                self.assertRaises(PermissionError) as raised,
            ):
                test_process._contain(process)
            self.assertIs(raised.exception, REFUSED)
            self.assertIsNone(process.returncode)
            for error in (
                OSError("injected listing failure"),
                ValueError("injected listing failure"),
            ):
                with (
                    self.subTest(error=type(error).__name__),
                    _fakes(error, frozenset()),
                ):
                    ended = process_quiescence.group_ended(process.pid)
                    self.assertFalse(ended)
        finally:
            process.wait(timeout=5)

    def test_quiescence_uses_the_member_list(self) -> None:
        process = _exited_leader()
        try:
            with _fakes((process.pid, OTHER), frozenset()):
                self.assertTrue(
                    process_quiescence.group_quiescent(process.pid)
                )
                self.assertTrue(process_quiescence.group_ended(process.pid))
                sole = getattr(process_quiescence, "sole_zombie", None)
                if sole is not None:
                    self.assertFalse(sole(process.pid))
            with _fakes((process.pid, OTHER), frozenset({OTHER})):
                self.assertFalse(
                    process_quiescence.group_quiescent(process.pid)
                )
                self.assertFalse(process_quiescence.group_ended(process.pid))
        finally:
            process.wait(timeout=5)

    def test_accepted_error_keeps_the_time_limit(self) -> None:
        process = _exited_leader()
        clock = [0.0]

        def now() -> float:
            value = clock[0]
            clock[0] = 2.0
            return value

        try:
            with (
                _fakes((process.pid, OTHER), frozenset()),
                mock.patch.object(test_process, "CLEANUP_SECONDS", 1),
                mock.patch.object(
                    test_process,
                    "time",
                    SimpleNamespace(monotonic=now, sleep=time.sleep),
                ),
                self.assertRaises(subprocess.TimeoutExpired),
            ):
                test_process._contain(process)
            self.assertIsNone(process.returncode)
        finally:
            process.wait(timeout=5)


class NativeGroupTests(unittest.TestCase):
    """Read the members of a real group and their ended state."""

    def test_exited_group_lists_each_member_as_ended(self) -> None:
        leader = _waiting_leader()
        members = [leader]
        try:
            members.extend(
                subprocess.Popen(
                    [sys.executable, "-c", "pass"],
                    process_group=leader.pid,
                )
                for _ in range(2)
            )
            _close_input(leader)
            for member in members:
                _await_exit(member)
            pids = sorted(member.pid for member in members)
            self.assertEqual(
                sorted(process_quiescence.group_members(leader.pid)), pids
            )
            for pid in pids:
                self.assertTrue(process_quiescence.member_ended(pid))
            self.assertTrue(process_quiescence.group_ended(leader.pid))
            test_process._contain(leader)
            self.assertEqual(leader.returncode, 0)
        finally:
            _close_input(leader)
            for member in members:
                member.wait(timeout=5)

    def test_running_member_is_not_ended(self) -> None:
        leader = _waiting_leader()
        member = subprocess.Popen(
            [sys.executable, "-c", READ_INPUT],
            stdin=subprocess.PIPE,
            process_group=leader.pid,
        )
        try:
            _close_input(leader)
            _await_exit(leader)
            self.assertTrue(process_quiescence.member_ended(leader.pid))
            self.assertFalse(process_quiescence.member_ended(member.pid))
            self.assertFalse(process_quiescence.group_ended(leader.pid))
            self.assertFalse(process_quiescence.group_quiescent(leader.pid))
        finally:
            _close_input(leader)
            _close_input(member)
            member.wait(timeout=5)
            leader.wait(timeout=5)

    def test_reaped_pid_counts_as_ended(self) -> None:
        process = subprocess.Popen([sys.executable, "-c", "pass"])
        process.wait(timeout=5)
        self.assertTrue(process_quiescence.member_ended(process.pid))


if __name__ == "__main__":
    unittest.main()
