"""muninn doctor reports the prompt recall mode."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from muninn import cli, hook, hook_retrieval
from tests.cli_support import CliCase, fake_run

FILES = ("recall.off", "recall.advisory")
STATES = ((), ("recall.off",), ("recall.advisory",), FILES)
OLD_STORE = ("recall-review.sqlite", "recall-review.sqlite-journal")
SHARED = "recall_mode"
PROMPT = "alphaterm betaterm gammaterm deltaterm"


def fixed_mode(home: Path) -> str:
    """Give advisory for each folder, with no look at the files."""
    return "advisory"


class DoctorCase(CliCase):
    """Runs doctor in a temp data folder with a fake launchctl."""

    def doctor(self) -> tuple[int, dict[str, Any]]:
        """Run doctor with a fake launchctl. Return code and answer."""

        def uid() -> int:
            return 501

        native = SimpleNamespace(
            getuid=uid, access=os.access, R_OK=os.R_OK, X_OK=os.X_OK
        )
        with (
            mock.patch.object(cli.obs, "run", fake_run()),
            mock.patch.object(cli.obs, "os", native),
        ):
            code, out, _ = self.muninn("doctor")
        return code, out

    def check(self, name: str) -> dict[str, Any]:
        """Run doctor and return the one check with this name."""
        out = self.doctor()[1]
        found = [c for c in out["checks"] if c["check"] == name]
        self.assertEqual(len(found), 1)
        return found[0]

    def recall_check(self) -> dict[str, Any]:
        """Run doctor and return the one recall check."""
        found = self.check("recall_mode")
        self.assertIsNot(found["ok"], False)
        self.assertEqual(found["level"], "info")
        return found

    def touch(self, *names: str) -> None:
        """Make each named file in the data folder."""
        for name in names:
            (self.home / name).touch(0o600)

    def only(self, *names: str) -> None:
        """Leave only the named mode files in the data folder."""
        for name in FILES:
            (self.home / name).unlink(missing_ok=True)
        self.touch(*names)

    def swap_rule(self) -> None:
        """Put a fixed answer into the shared rule function."""
        rule = getattr(hook_retrieval, SHARED)
        self.addCleanup(setattr, rule, "__code__", rule.__code__)
        rule.__code__ = fixed_mode.__code__


class DoctorRecallModeTests(DoctorCase):
    """The recall_mode check follows the rule of the prompt hook."""

    def test_no_file_is_advisory(self) -> None:
        self.assertEqual(self.recall_check()["detail"], "advisory")

    def test_advisory_file(self) -> None:
        self.touch("recall.advisory")
        self.assertEqual(self.recall_check()["detail"], "advisory")

    def test_off_file(self) -> None:
        self.touch("recall.off")
        self.assertEqual(self.recall_check()["detail"], "off")

    def test_off_wins_over_advisory(self) -> None:
        self.touch("recall.off", "recall.advisory")
        self.assertEqual(self.recall_check()["detail"], "off")

    def test_only_two_values(self) -> None:
        for names in STATES:
            self.only(*names)
            with self.subTest(names=names):
                expected = "off" if "recall.off" in names else "advisory"
                self.assertEqual(self.recall_check()["detail"], expected)

    def test_check_is_ok_true(self) -> None:
        for names in STATES:
            self.only(*names)
            self.assertIs(self.recall_check()["ok"], True)

    def test_exit_code_and_ok_do_not_change(self) -> None:
        code, out = self.doctor()
        for names in (("recall.advisory",), FILES):
            self.touch(*names)
            with self.subTest(names=names):
                new_code, new_out = self.doctor()
                self.assertEqual(new_code, code)
                self.assertEqual(new_out["ok"], out["ok"])

    def test_doctor_changes_no_mode_file(self) -> None:
        self.recall_check()
        for name in FILES:
            self.assertFalse((self.home / name).exists())
        self.touch(*FILES)
        self.recall_check()
        for name in FILES:
            self.assertTrue((self.home / name).exists())


class SharedRuleTests(DoctorCase):
    """The hook and doctor take the mode from one function."""

    def prompt(self) -> dict[str, object]:
        """Return the hook input of one ordinary prompt."""
        return {
            "hook_event_name": "UserPromptSubmit",
            "cwd": str(self.repo),
            "session_id": "sess-now",
            "prompt": PROMPT,
        }

    def test_doctor_uses_the_shared_rule(self) -> None:
        self.touch("recall.off")
        self.swap_rule()
        self.assertEqual(self.recall_check()["detail"], "advisory")

    def test_hook_uses_the_shared_rule(self) -> None:
        self.touch("recall.off")
        self.swap_rule()
        payload = self.prompt()
        out = hook.prompt_submit(payload, "claude", self.env)
        self.assertIn("hookSpecificOutput", out)
        self.assertEqual(out, hook_retrieval.advisory_output(payload))

    def test_hook_keeps_its_trace_codes(self) -> None:
        cases = (
            ((), "recall_advisory"),
            (("recall.advisory",), "recall_advisory"),
            (("recall.off",), "recall_off"),
            (FILES, "recall_off"),
        )
        for names, code in cases:
            self.only(*names)
            with self.subTest(names=names):
                trace: dict[str, object] = {}
                out = hook.prompt_submit(
                    self.prompt(), "claude", self.env, trace=trace
                )
                self.assertEqual(trace.get("skipped"), code)
                self.assertEqual(
                    "hookSpecificOutput" in out, code == "recall_advisory"
                )


class OldReviewStoreTests(DoctorCase):
    """Doctor accepts the review store that an earlier version left."""

    def leave_old_store(self) -> None:
        """Make the old review store and its journal, each private."""
        for name in OLD_STORE:
            path = self.home / name
            path.write_bytes(b"old review data")
            path.chmod(0o600)

    def test_old_review_store_is_not_an_unexpected_file(self) -> None:
        self.assertIs(self.check("unexpected_files")["ok"], True)
        modes = self.check("file_modes")["ok"]
        self.leave_old_store()
        found = self.check("unexpected_files")
        self.assertIs(found["ok"], True)
        self.assertEqual(found["detail"], "")
        self.assertIs(self.check("file_modes")["ok"], modes)

    def test_doctor_keeps_the_old_review_store(self) -> None:
        self.leave_old_store()
        self.doctor()
        for name in OLD_STORE:
            with self.subTest(name=name):
                data = (self.home / name).read_bytes()
                self.assertEqual(data, b"old review data")

    def test_a_different_file_is_still_unexpected(self) -> None:
        self.leave_old_store()
        stray = self.home / "stray.bak"
        stray.write_bytes(b"x")
        stray.chmod(0o600)
        found = self.check("unexpected_files")
        self.assertIs(found["ok"], False)
        self.assertEqual(found["detail"], "stray.bak")
