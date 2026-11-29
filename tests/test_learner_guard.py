"""Check the run folder and the tool guard of each learning run."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from tests.ingest_support import TID
from tests.learner_run_support import ROOT, LearnerRunCase, ref
from tests.test_classify import reply, user_msg

LAUNCHER = str(ROOT / "bin" / "muninn")
OPERATORS = (";", "|", "&", "$", "`", "<", ">", "(", ")")


def call(tool: str, given: dict[str, Any]) -> list[str]:
    """Build one tool call as Claude Code gives it to a PreToolUse hook."""
    payload = {
        "session_id": "s",
        "transcript_path": "/dev/null",
        "cwd": "/",
        "permission_mode": "default",
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "tool_input": given,
        "tool_use_id": "t",
    }
    return [tool, json.dumps(payload)]


def bash(command: str) -> list[str]:
    """Build one Bash tool call."""
    return call("Bash", {"command": command})


class FolderTests(LearnerRunCase):
    """Each run starts in its own empty temp folder."""

    def two_runs(self, provider: str) -> list[dict[str, Any]]:
        """Learn two parts of one session with the given provider."""
        path = self.queue("use zebra storage", "ok")
        self.provider(provider)
        self.drain()
        self.append(path, [user_msg(3, "use tabs"), reply(4, "ok")])
        self.run_ingest()
        self.drain()
        runs = self.runs()
        self.assertEqual(len(runs), 2)
        return runs

    def assert_new_empty_folders(self, provider: str) -> None:
        """Require two different empty folders below the temp folder."""
        runs = self.two_runs(provider)
        temp = Path(tempfile.gettempdir()).resolve()
        for run in runs:
            self.assertEqual(run["files"], [])
            folder = Path(run["cwd"]).resolve()
            self.assertTrue(folder.is_relative_to(temp), folder)
            self.assertNotEqual(folder, temp)
        self.assertNotEqual(runs[0]["cwd"], runs[1]["cwd"])

    def test_each_claude_run_has_a_new_empty_folder(self) -> None:
        self.assert_new_empty_folders("claude")

    def test_each_codex_run_has_a_new_empty_folder(self) -> None:
        self.assert_new_empty_folders("codex")


class GuardTests(LearnerRunCase):
    """The hook of a Claude run lets only the read commands pass."""

    def assert_verdicts(self, wanted: str, *calls: list[str]) -> None:
        """Run the hook of one learning run on each tool call."""
        self.set_plan(probes=list(calls))
        self.queue("use zebra storage", "ok")
        self.drain()
        found = json.loads((self.tmp / "verdicts.json").read_text())
        for (_, text), verdict in zip(calls, found, strict=True):
            with self.subTest(call=text):
                self.assertEqual(verdict, wanted)

    def test_read_commands_pass(self) -> None:
        self.assert_verdicts(
            "pass",
            bash(f"{LAUNCHER} session {TID}"),
            bash(f"{LAUNCHER} open {ref(2)}"),
            bash(f'{LAUNCHER} search "zebra storage"'),
            bash(f"{LAUNCHER} search zebra --session {TID} --all-projects"),
            bash(f"{LAUNCHER} quote-check {ref(2)} 'use zebra'"),
        )

    def test_other_commands_are_refused(self) -> None:
        self.assert_verdicts(
            "deny",
            bash("cat notes.txt"),
            bash("head -n 1 notes.txt"),
            bash("grep -r zebra ."),
            bash("ls"),
            bash(f"cat {LAUNCHER}"),
            bash(f"{LAUNCHER}-uninstall"),
            bash(f"{LAUNCHER} erase --event {ref(2)} --yes"),
            bash(f"{LAUNCHER} know list"),
            bash(f"MUNINN_HOME=/tmp {LAUNCHER} search zebra"),
        )

    def test_other_tools_are_refused(self) -> None:
        self.assert_verdicts(
            "deny",
            call("Read", {"file_path": "/etc/hosts"}),
            call("Grep", {"pattern": "zebra"}),
            call("Write", {"file_path": "x", "content": "y"}),
        )

    def test_shell_operators_are_refused(self) -> None:
        calls = [bash(f"{LAUNCHER} search a{mark}b") for mark in OPERATORS]
        calls += [bash(f"{LAUNCHER} search 'a{mark}b'") for mark in OPERATORS]
        calls.append(bash(f"{LAUNCHER} open {ref(2)}; cat notes.txt"))
        calls.append(bash(f"{LAUNCHER} open {ref(2)} > notes.txt"))
        self.assert_verdicts("deny", *calls)

    def test_second_line_is_refused(self) -> None:
        self.assert_verdicts(
            "deny",
            bash(f"{LAUNCHER} search zebra\ncat notes.txt"),
            bash(f"{LAUNCHER} search zebra\rcat notes.txt"),
        )

    def test_unreadable_call_is_refused(self) -> None:
        self.assert_verdicts(
            "deny",
            ["Bash", "not json"],
            call("Bash", {}),
        )

    def test_answer_tool_passes(self) -> None:
        self.assert_verdicts("pass", call("StructuredOutput", {"items": []}))

    def test_run_does_not_inherit_a_mode_without_hooks(self) -> None:
        os.environ["CLAUDE_CODE_SAFE_MODE"] = "1"
        os.environ["CLAUDE_CODE_SIMPLE"] = "1"
        self.queue("use zebra storage", "ok")
        self.drain()
        self.assertEqual(self.runs()[0]["unsafe_env"], [])
