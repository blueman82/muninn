"""Check that each new owner message reaches exactly one small run."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from typing import Any

from muninn import review_settings
from tests.ingest_support import TID
from tests.learner_run_support import ROOT, LearnerRunCase, ref
from tests.notes_support import do_notes
from tests.policy_patch import patched_policy
from tests.test_classify import reply, user_msg


class PartTests(LearnerRunCase):
    """Long and new sessions are split, never cut."""

    def given(self) -> Counter[str]:
        """Count the runs that name each ref."""
        return Counter(name for run in self.runs() for name in self.refs(run))

    def test_many_owner_messages_make_several_parts(self) -> None:
        texts: list[str] = []
        for number in range(45):
            texts += [f"wish number {number}", "ok"]
        self.queue(*texts)
        self.drain(8)
        expected = Counter(ref(2 + 2 * number) for number in range(45))
        self.assertEqual(self.given(), expected)
        for run in self.runs():
            self.assertLessEqual(len(self.refs(run)), 20)

    def test_long_session_loses_no_early_message(self) -> None:
        records: list[dict[str, Any]] = [user_msg(1, "early wish")]
        for number in range(250):
            text = "word " * 12000 if number % 10 == 0 else "short"
            records.append(reply(2 + number, text))
        records += [user_msg(252, "late wish"), reply(253, "ok")]
        self.queue_records(records)
        self.drain(10)
        self.assertEqual(self.given(), Counter([ref(2), ref(253)]))

    def test_catch_up_puts_new_messages_in_one_run(self) -> None:
        path = self.session(TID, "old wish", "ok")
        self.run_ingest()
        self.learn_on()
        records: list[dict[str, Any]] = []
        for number in range(5):
            records.append(user_msg(3 + 2 * number, f"new wish {number}"))
            records.append(reply(4 + 2 * number, "ok"))
        self.append(path, records)
        self.run_ingest()
        self.drain(8)
        self.assertEqual(len(self.runs()), 1)
        self.assertEqual(
            self.refs(self.runs()[0]),
            {ref(4 + 2 * number) for number in range(5)},
        )

    def test_hook_lines_make_parts_of_twenty_at_the_maximum(self) -> None:
        path = self.session(TID, "old wish", "ok")
        self.run_ingest()
        self.learn_on()
        records: list[dict[str, Any]] = []
        for number in range(25):
            records.append(user_msg(3 + 2 * number, f"new wish {number}"))
            records.append(reply(4 + 2 * number, "ok"))
        self.append(path, records)
        self.run_ingest()
        payload = {
            "hook_event_name": "SessionEnd",
            "session_id": TID,
            "cwd": str(self.repo),
            "transcript_path": str(path),
            "reason": "other",
        }
        command = [sys.executable, "-m", "muninn", "hook", "session-end"]
        done = subprocess.run(
            [*command, "--provider", "codex"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            env=dict(os.environ),
            check=False,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        do_notes(self.home, os.environ)
        queued = self.value(
            "SELECT count(*) FROM review_request WHERE trigger='hook'"
        )
        self.assertGreater(queued, 0)
        self.drain(8)
        expected = Counter(ref(4 + 2 * number) for number in range(25))
        self.assertEqual(self.given(), expected)
        self.assertEqual(len(self.runs()), 2)
        for run in self.runs():
            self.assertLessEqual(len(self.refs(run)), 20)

    def test_oversized_record_is_skipped_and_the_rest_learned(self) -> None:
        small = review_settings.POLICY.model_copy(
            update={"max_input_bytes": 65_536}
        )
        self.enterContext(patched_policy(small))
        self.queue_records(
            [
                user_msg(1, "early wish"),
                reply(2, "y" * 70_000),
                user_msg(3, "late wish"),
                reply(4, "ok"),
            ]
        )
        self.drain(8)
        self.assertEqual(self.given(), Counter([ref(2), ref(4)]))
        log = (self.home / "calls.jsonl").read_text()
        events = [json.loads(x).get("event") for x in log.splitlines()]
        self.assertEqual(events.count("review_skipped"), 1)

    def test_part_without_an_owner_message_starts_no_run(self) -> None:
        path = self.session(TID, "old wish", "ok")
        self.run_ingest()
        self.learn_on()
        self.append(path, [reply(3, "more"), reply(4, "even more")])
        self.run_ingest()
        self.drain(6)
        self.assertEqual(self.runs(), [])
        self.assertEqual(
            self.value(
                "SELECT count(*) FROM review_request "
                "WHERE state IN ('running','waiting')"
            ),
            0,
        )
