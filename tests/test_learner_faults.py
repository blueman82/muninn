"""Check that faults neither stop the poller nor lose work."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from unittest import mock

from muninn import cli_serve, review_settings
from muninn.review_learner import Learner
from tests.ingest_support import BASE, TID, rollout
from tests.learner_run_support import ROOT, LearnerRunCase, item, ref
from tests.policy_patch import patched_policy
from tests.test_classify import reply, user_msg

OWNER = "use zebra storage"
SENTENCE = "Use zebra storage."


class Raising:
    """Stand in for a learner whose every step fails."""

    def __init__(self, calls: list[str]) -> None:
        """Remember where to note each step."""
        self.calls = calls

    def tick(self, now: float) -> None:
        """Note the step and fail with a secret message."""
        self.calls.append("learn")
        raise ValueError("SECRET-TEXT")


class PollerTests(LearnerRunCase):
    """The index poller outlives learning errors."""

    def test_learning_error_does_not_stop_the_poller(self) -> None:
        calls: list[str] = []
        poller = cli_serve._Poller(self.home, self.env, 0.5)
        self.addCleanup(poller.close)

        def step() -> None:
            calls.append("pass")
            if calls.count("pass") == 3:
                poller.stop_requested = True

        with (
            mock.patch.object(poller, "learner", Raising(calls)),
            mock.patch.object(poller, "step", step),
        ):
            self.assertEqual(poller.run(), (0, None))
        self.assertEqual(calls[0], "pass")
        self.assertEqual(calls.count("pass"), 3)
        self.assertIn("learn", calls)
        text = (self.home / "poller.log").read_text()
        self.assertNotIn("SECRET-TEXT", text)
        records = [json.loads(x) for x in text.splitlines()]
        names = [x.get("exc") for x in records]
        self.assertEqual(names.count("ValueError"), 1)

    def test_changed_source_does_not_block_the_others(self) -> None:
        first = self.session(TID, "old wish", "ok")
        self.run_ingest()
        second = self.write(
            rollout(BASE),
            [self.meta(BASE), user_msg(1, "old"), reply(2, "ok")],
        )
        self.run_ingest()
        self.learn_on()
        self.append(first, [user_msg(3, "more"), reply(4, "ok")])
        self.append(second, [user_msg(3, "other"), reply(4, "ok")])
        self.run_ingest()
        raw = first.read_bytes()
        first.write_bytes(raw.replace(b"0.0.0", b"0.0.1", 1))
        learner = Learner(self.home)
        for number in range(8):
            learner.tick(time.time() + 10 * number)
        named = {name for run in self.runs() for name in self.refs(run)}
        self.assertIn(ref(4, BASE), named)

    def test_serve_is_not_stale_during_a_run(self) -> None:
        self.set_plan(sleep=12, status=True)
        self.queue(OWNER, "ok")
        serve = subprocess.Popen(
            [sys.executable, "-m", "muninn", "serve", "--interval", "3"],
            cwd=ROOT,
            env=dict(os.environ),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(serve.kill)
        fresh = self.tmp / "fresh.json"
        end = time.monotonic() + 60
        while not fresh.exists() and time.monotonic() < end:
            time.sleep(0.2)
        time.sleep(0.2)
        self.assertEqual(json.loads(fresh.read_text())["poller"], "ok")
        serve.send_signal(signal.SIGTERM)
        self.assertEqual(serve.wait(timeout=30), 0)


def gone(pid: int) -> bool:
    """Wait up to 5 s for a process to end."""
    end = time.monotonic() + 5
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


def kill_left_over(pid: int) -> None:
    """Remove a process that a failed test left behind."""
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGKILL)


class StopCase(LearnerRunCase):
    """Stop serve while a model program hangs."""

    def stopped_run(self) -> list[int]:
        """Stop serve during a run; return the model and child pids."""
        self.set_plan(mode="hang")
        self.queue(OWNER, "ok")
        serve = subprocess.Popen(
            [sys.executable, "-m", "muninn", "serve", "--interval", "3"],
            cwd=ROOT,
            env=dict(os.environ),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(serve.kill)
        named = self.tmp / "pids.json"
        end = time.monotonic() + 60
        while not named.exists() and time.monotonic() < end:
            time.sleep(0.2)
        pids: list[int] = json.loads(named.read_text())
        for pid in pids:
            self.addCleanup(kill_left_over, pid)
        serve.send_signal(signal.SIGTERM)
        self.assertEqual(serve.wait(timeout=20), 0)
        return pids


class StopTests(StopCase):
    """A stop ends the run and is no failure of the request."""

    clock = 0.0

    def later(self) -> None:
        """Tick a new learner two hours after the last such tick."""
        self.clock += 7200.0
        self.learn_once(self.clock)

    def time_outs(self, wanted: int) -> None:
        """Tick until this many attempts have timed out."""
        sql = "SELECT count(*) FROM review_attempt WHERE error_code='deadline'"
        for _ in range(8):
            if self.value(sql) >= wanted:
                break
            self.later()
        self.assertEqual(self.value(sql), wanted)

    def state(self) -> str:
        """Return the state of the only request."""
        return str(self.value("SELECT state FROM review_request"))

    def deadline(self, seconds: float) -> None:
        """Use a short time limit until the test ends."""
        policy = review_settings.POLICY.model_copy(
            update={"deadline_seconds": seconds}
        )
        self.enterContext(patched_policy(policy))

    def test_stop_signal_ends_serve_and_the_model_process(self) -> None:
        for pid in self.stopped_run():
            self.assertTrue(gone(pid), pid)

    def test_stopped_run_does_not_count_as_a_time_out(self) -> None:
        self.stopped_run()
        self.deadline(2.0)
        self.time_outs(2)
        self.assertEqual(self.state(), "waiting")
        self.set_plan(mode="ok", items=[item(SENTENCE, 2, OWNER)])
        self.deadline(60.0)
        self.later()
        self.assertEqual(self.sentences(), [SENTENCE])

    def test_only_time_outs_of_this_policy_count_to_three(self) -> None:
        self.set_plan(mode="fail")
        self.queue(OWNER, "ok")
        self.deadline(2.0)
        self.later()
        self.later()
        self.set_plan(mode="hang")
        self.time_outs(2)
        self.assertEqual(self.state(), "waiting")
        self.deadline(2.5)
        self.time_outs(3)
        self.assertEqual(self.state(), "waiting")
        self.time_outs(5)
        self.assertEqual(self.state(), "failed")


class LockTests(LearnerRunCase):
    """A busy writer lock at the end of a run loses nothing."""

    def locked_run(self) -> None:
        """Run once while a second process holds the lock at the end."""
        self.queue(OWNER, "ok")
        learner = Learner(self.home)
        learner.tick(time.time())
        self.assertEqual((self.tmp / "locked.txt").read_text(), "ready\n")
        time.sleep(4)
        self.set_plan(hold_lock=False)
        learner.tick(time.time())

    def test_answer_is_written_without_a_second_run(self) -> None:
        self.set_plan(hold_lock=True, items=[item(SENTENCE, 2, OWNER)])
        self.locked_run()
        self.assertEqual(self.sentences(), [SENTENCE])
        self.assertEqual(len(self.runs()), 1)
        self.assertEqual(
            self.value("SELECT state FROM review_request"), "completed"
        )

    def test_erase_during_the_lock_wait_drops_the_answer(self) -> None:
        self.second_part(hold_lock=True)
        locked = self.tmp / "locked.txt"
        learner = Learner(self.home)
        learner.tick(time.time())
        for _ in range(3):
            if locked.exists():
                break
            learner = Learner(self.home)
            learner.tick(time.time())
        self.assertEqual(locked.read_text(), "ready\n")
        time.sleep(4)
        code, out, _ = self.muninn("erase", "--event", ref(4), "--yes")
        self.assertEqual(code, 0, out)
        self.set_plan(hold_lock=False)
        learner.tick(time.time())
        self.assertEqual(self.sentences(), [SENTENCE])

    def test_failure_is_written_when_the_lock_is_free(self) -> None:
        self.set_plan(hold_lock=True, mode="fail")
        self.locked_run()
        self.assertEqual(
            self.value("SELECT error_code FROM review_attempt"), "unavailable"
        )
        self.assertEqual(
            self.value("SELECT state FROM review_request"), "waiting"
        )
        self.assertEqual(
            self.value("SELECT state FROM review_call"), "completed"
        )


class ClockTests(LearnerRunCase):
    """Times are read when the event happens."""

    def test_call_end_is_later_than_its_start(self) -> None:
        self.set_plan(sleep=2)
        self.queue(OWNER, "ok")
        self.learn_once()
        self.assertGreater(
            self.value("SELECT ended_at-reserved_at FROM review_call"), 1.5
        )

    def test_retry_waits_after_the_end_of_a_time_out(self) -> None:
        policy = review_settings.POLICY.model_copy(
            update={"deadline_seconds": 2.0}
        )
        self.set_plan(mode="hang")
        self.queue(OWNER, "ok")
        with patched_policy(policy):
            self.learn_once()
        ended = time.time()
        self.assertEqual(
            self.value("SELECT error_code FROM review_attempt"), "deadline"
        )
        self.assertGreater(
            self.value("SELECT retry_at FROM review_request"), ended + 4
        )

    def test_one_run_may_take_ten_minutes(self) -> None:
        self.assertEqual(review_settings.POLICY.deadline_seconds, 600.0)


class RetryTests(LearnerRunCase):
    """A temporary problem never fails a request for good."""

    def fail_often(self) -> None:
        """Tick six times, each long after the last retry time."""
        for number in range(6):
            self.learn_once(7200.0 * (number + 1))

    def assert_waits_an_hour(self) -> None:
        """Require a waiting request with a retry about an hour ahead."""
        self.assertEqual(
            self.value("SELECT state FROM review_request"), "waiting"
        )
        self.assertEqual(self.value("SELECT count(*) FROM review_attempt"), 6)
        wait = self.value("SELECT retry_at FROM review_request") - time.time()
        self.assertGreater(wait, 3000)
        self.assertLess(wait, 3700)

    def test_missing_program_recovers_when_it_is_back(self) -> None:
        self.set_plan(items=[item(SENTENCE, 2, OWNER)])
        self.queue(OWNER, "ok")
        self.present = False
        self.fail_often()
        self.assert_waits_an_hour()
        self.present = True
        self.learn_once(100_000.0)
        self.assertEqual(self.sentences(), [SENTENCE])

    def test_failed_program_keeps_the_request_waiting(self) -> None:
        self.set_plan(mode="fail")
        self.queue(OWNER, "ok")
        self.fail_often()
        self.assert_waits_an_hour()

    def test_error_answer_is_temporary(self) -> None:
        self.set_plan(mode="is_error")
        self.queue(OWNER, "ok")
        self.learn_once()
        self.assertEqual(
            self.value("SELECT error_code FROM review_attempt"), "unavailable"
        )
        self.assertEqual(
            self.value("SELECT state FROM review_request"), "waiting"
        )
