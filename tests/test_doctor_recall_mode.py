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

    def recall_check(self) -> dict[str, Any]:
        """Run doctor and return the one recall check."""
        out = self.doctor()[1]
        found = [c for c in out["checks"] if c["check"] == "recall_mode"]
        self.assertEqual(len(found), 1)
        self.assertIsNot(found[0]["ok"], False)
        self.assertEqual(found[0]["level"], "info")
        return found[0]

    def touch(self, *names: str) -> None:
        """Make each named file in the data folder."""
        for name in names:
            (self.home / name).touch(0o600)

    def swap_rule(self) -> None:
        """Put a fixed answer into the shared rule function."""
        rule = getattr(hook_retrieval, SHARED)
        self.addCleanup(setattr, rule, "__code__", rule.__code__)
        rule.__code__ = fixed_mode.__code__


class DoctorRecallModeTests(DoctorCase):
    """The recall_mode check follows the rule of the prompt hook."""

    def test_no_file_is_on(self) -> None:
        self.assertEqual(self.recall_check()["detail"], "on")

    def test_advisory_file(self) -> None:
        self.touch("recall.advisory")
        self.assertEqual(self.recall_check()["detail"], "advisory")

    def test_off_file(self) -> None:
        self.touch("recall.off")
        self.assertEqual(self.recall_check()["detail"], "off")

    def test_off_wins_over_advisory(self) -> None:
        self.touch("recall.off", "recall.advisory")
        self.assertEqual(self.recall_check()["detail"], "off")

    def test_check_is_ok_true(self) -> None:
        for names in ((), ("recall.off",), ("recall.advisory",), FILES):
            for name in FILES:
                (self.home / name).unlink(missing_ok=True)
            self.touch(*names)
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
            ("recall.advisory", "recall_advisory"),
            ("recall.off", "recall_off"),
        )
        for name, code in cases:
            self.touch(name)
            trace: dict[str, object] = {}
            out = hook.prompt_submit(
                self.prompt(), "claude", self.env, trace=trace
            )
            self.assertEqual(trace.get("skipped"), code)
            self.assertEqual("hookSpecificOutput" in out, name != FILES[0])
