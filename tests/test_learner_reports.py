"""Check the reports, the leftovers and the changed decision record."""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from muninn import platform_lock, review_codes, review_provider_codex
from tests.cli_support import CliCase
from tests.home_support import initialize
from tests.learner_run_support import ROOT, LearnerRunCase

DOCS = ROOT / "docs"
DEAD = ("auth", "budget", "budget_clock_reversed")


class DoctorTests(LearnerRunCase):
    """An attempt that runs is not abandoned."""

    def test_running_attempt_is_not_reported_abandoned(self) -> None:
        self.set_plan(health=True)
        self.queue("use zebra storage", "ok")
        self.learn_once()
        rows = json.loads((self.tmp / "health.json").read_text())
        found = {row[0]: row[1] for row in rows}
        self.assertIs(found["review_abandoned"], True)


class HookOffTests(CliCase):
    """Learning off is a choice, not a store failure."""

    def setUp(self) -> None:
        super().setUp()
        initialize(self.home)

    def test_hooks_log_no_failure_with_learning_off(self) -> None:
        for event, native, extra in (
            ("session-end", "SessionEnd", {"reason": "other"}),
            (
                "pre-compact",
                "PreCompact",
                {"trigger": "manual", "custom_instructions": None},
            ),
        ):
            payload = {
                "hook_event_name": native,
                "session_id": "s",
                "cwd": str(self.repo),
                "transcript_path": str(self.tmp / "none.jsonl"),
                **extra,
            }
            done = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "muninn",
                    "hook",
                    event,
                    "--provider",
                    "claude",
                ],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                cwd=ROOT,
                env=self.env,
                check=False,
            )
            self.assertEqual((done.returncode, done.stdout), (0, "{}\n"))
        log = self.home / "calls.jsonl"
        text = log.read_text() if log.exists() else ""
        for line in text.splitlines():
            record = json.loads(line)
            self.assertNotIn("missed_acknowledgments", record)
            self.assertNotIn("recovery_gaps", record)
            self.assertIsNot(record.get("accepted"), False)
            self.assertNotIn(
                record.get("error"),
                ("unavailable", "review_policy_required"),
            )


class LookupTests(unittest.TestCase):
    """The launchd PATH holds no user program folder."""

    def test_codex_is_found_under_the_launchd_path(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            program = Path(name) / ".local" / "bin" / "codex"
            program.parent.mkdir(parents=True)
            program.write_text("#!/bin/sh\n")
            program.chmod(0o755)
            env = {"HOME": name, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
            with mock.patch.dict(os.environ, env):
                found = review_provider_codex.find_executable()
        self.assertEqual(found, str(program))


class LeftoverTests(unittest.TestCase):
    """Parts that no code uses are gone."""

    def test_codes_without_a_source_are_gone(self) -> None:
        self.assertEqual(set(DEAD) & set(review_codes.CODES), set())

    def test_guides_do_not_name_the_dead_codes(self) -> None:
        reference = (DOCS / "REFERENCE.md").read_text(encoding="utf-8")
        self.assertNotIn("| `budget_clock_reversed` |", reference)
        guide = (DOCS / "USER-GUIDE.md").read_text(encoding="utf-8")
        self.assertNotIn("`auth`", guide)

    def test_design_note_links_only_to_files_that_exist(self) -> None:
        text = (DOCS / "memory-lifecycle-design.md").read_text("utf-8")
        missing = [
            target
            for target in re.findall(r"\]\(([^)#:]+)(?:#[^)]*)?\)", text)
            if not (DOCS / target).exists()
        ]
        self.assertEqual(missing, [])

    def test_release_check_ignores_the_supervisor_lock(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            data = Path(name)
            self.assertTrue(platform_lock.released(data))
            self.assertFalse((data / "review.supervisor.lock").exists())
            held = data / "review.supervisor.lock"
            fd = os.open(held, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                self.assertTrue(platform_lock.released(data))
            finally:
                os.close(fd)


class DecisionRecordTests(unittest.TestCase):
    """The decision record gives the approved change to ADR 0022."""

    def test_record_and_its_row_give_the_approved_change(self) -> None:
        adr = (DOCS / "adr" / "0022-provenance-trust.md").read_text("utf-8")
        self.assertIn("2026-11-25", adr)
        self.assertIn("muninn know show --proof", adr)
        index = (DOCS / "adr" / "README.md").read_text("utf-8")
        row = next(
            line for line in index.splitlines() if line.startswith("| [0022]")
        )
        self.assertIn("2026-11-25", row)
