"""The tool output switch of the CLI and the question of the installer.

Synthetic provider trees, a temp MUNINN_HOME and the installer fakes only.
"""

from __future__ import annotations

import argparse
import dataclasses
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from install import entry
from install import installer as co
from install.context import Ctx
from muninn import store
from tests.classify_claude_support import claude_rec, tool_result, tool_use
from tests.cli_support import CliCase
from tests.installer_support import World
from tests.store_support import assert_private

FIRST = "zephyrquill"
SECOND = "marblefinch"
QUESTION = "Keep full tool output? [Y/n]"
OFF_FILE = "tool-output.off"


class SwitchTests(CliCase):
    """``muninn tool-output`` turns new copies of tool output on or off."""

    def setUp(self) -> None:
        super().setUp()
        self.conn.close()

    def claude_session(self, session: str, output: str) -> Path:
        """Write a Claude session that runs one Bash call.

        Args:
            session: The session id, also the file stem.
            output: The text of the tool result.

        Returns:
            The transcript path.
        """
        cwd = str(self.repo)
        call = tool_use("Bash", {"command": "cat notes.txt"}, "toolu_9")
        records = [
            claude_rec("user", "read the notes", cwd=cwd, sessionId=session),
            claude_rec("assistant", [call], cwd=cwd, sessionId=session),
            claude_rec(
                "user",
                [tool_result("toolu_9", output)],
                cwd=cwd,
                sessionId=session,
            ),
        ]
        rel = f"-work-repo/{session}.jsonl"
        return self.write(rel, records, root="claude-projects")

    def switch(self, word: str) -> str:
        """Run ``muninn tool-output WORD``.

        Args:
            word: ``on``, ``off`` or ``status``.

        Returns:
            The state in the answer.
        """
        code, out, _ = self.muninn("tool-output", word)
        self.assertEqual(code, 0, out)
        return out["tool_output"]

    def outputs(self) -> list[str]:
        """Return the text of each stored tool output event.

        Returns:
            The texts.
        """
        with closing(store.connect_ro(store.db_path(self.home))) as conn:
            rows = conn.execute(
                "SELECT text FROM event WHERE kind = 'tool_output'"
            ).fetchall()
        return [row[0] for row in rows]

    def tool_hits(self, word: str) -> list[object]:
        """Search every project and return the tool output hits.

        Args:
            word: The query.

        Returns:
            The ``tool_output_hits`` list.
        """
        code, out, _ = self.muninn("search", word, "--all-projects")
        self.assertEqual(code, 0, out)
        return out["tool_output_hits"]

    def test_status_is_on_with_no_switch_file(self) -> None:
        self.assertEqual(self.switch("status"), "on")
        self.assertFalse((self.home / OFF_FILE).exists())

    def test_off_stops_new_copies_and_keeps_stored_output(self) -> None:
        self.claude_session("sess-1", f"first notes {FIRST}\n")
        self.assertEqual(self.muninn("ingest")[0], 0)
        self.assertEqual(self.switch("off"), "off")
        self.assertEqual(self.switch("status"), "off")
        assert_private(self, self.home / OFF_FILE)
        self.claude_session("sess-2", f"second notes {SECOND}\n")
        self.assertEqual(self.muninn("ingest")[0], 0)
        self.assertEqual(len(self.tool_hits(FIRST)), 1)
        self.assertEqual(self.tool_hits(SECOND), [])
        self.assertFalse(any(SECOND in text for text in self.outputs()))
        self.assertEqual(self.switch("on"), "on")
        self.assertFalse((self.home / OFF_FILE).exists())


class QuestionTests(unittest.TestCase):
    """The installer asks whether to keep full tool output."""

    def setUp(self) -> None:
        self.w = World(self)
        self.data = self.w.home / ".local/share/muninn"
        self.off = self.data / OFF_FILE

    def choose(self, ctx: Ctx, answer: str | None) -> mock.Mock:
        """Ask the question and keep the answer in ``ctx``.

        Args:
            ctx: The context of the install.
            answer: What the person types. None means no terminal.

        Returns:
            The fake ``input``.
        """
        tty = answer is not None
        stdin = mock.Mock(isatty=lambda: tty)
        with (
            mock.patch.object(sys, "stdin", stdin),
            mock.patch("builtins.input", return_value=answer or "") as ask,
        ):
            ctx.tool_output = co.choose_tool_output(ctx)
        return ask

    def test_empty_answer_keeps_tool_output(self) -> None:
        ctx = self.w.ctx(fresh=True)
        ask = self.choose(ctx, "")
        ask.assert_called_once()
        self.assertIn(QUESTION, ask.call_args.args[0])
        self.assertIs(ctx.tool_output, True)

    def test_answers_select_the_state(self) -> None:
        answers = (
            ("n", False),
            ("N", False),
            ("no", False),
            (" No ", False),
            ("y", True),
            ("yes", True),
            ("", True),
        )
        for answer, expected in answers:
            with self.subTest(answer=answer):
                ctx = self.w.ctx(fresh=True)
                self.choose(ctx, answer)
                self.assertIs(ctx.tool_output, expected)

    def test_no_terminal_asks_nothing_and_keeps_it_on(self) -> None:
        ctx = self.w.ctx(fresh=True)
        ask = self.choose(ctx, None)
        ask.assert_not_called()
        self.assertIs(ctx.tool_output, True)

    def test_no_terminal_keeps_an_earlier_off(self) -> None:
        self.data.mkdir(parents=True)
        self.off.touch(0o600)
        ctx = self.w.ctx(fresh=True)
        ask = self.choose(ctx, None)
        ask.assert_not_called()
        self.assertIs(ctx.tool_output, False)

    def test_dry_run_asks_nothing(self) -> None:
        ctx = self.w.ctx(fresh=True, dry_run=True)
        ask = self.choose(ctx, "n")
        ask.assert_not_called()
        self.assertIs(ctx.tool_output, True)

    def test_install_with_off_makes_the_private_file(self) -> None:
        ctx = self.w.ctx(fresh=True)
        ctx.tool_output = False
        co.install(ctx, self.w.repo, self.w.sha)
        assert_private(self, self.off)

    def test_install_with_on_removes_the_file(self) -> None:
        first = self.w.ctx(fresh=True)
        first.tool_output = False
        co.install(first, self.w.repo, self.w.sha)
        self.off.touch(0o600)
        ctx = dataclasses.replace(
            self.w.ctx(upgrade=True), ts="20261002T000000Z"
        )
        ctx.tool_output = True
        co.install(ctx, self.w.repo, self.w.sha)
        self.assertFalse(self.off.exists())

    def test_command_asks_and_uses_the_answer(self) -> None:
        ctx = self.w.ctx(fresh=True)
        args = argparse.Namespace(repo=self.w.repo, sha=self.w.sha)
        stdin = mock.Mock(isatty=lambda: True)
        with (
            mock.patch.object(co, "choose_cursor_hooks", return_value=False),
            mock.patch.object(sys, "stdin", stdin),
            mock.patch("builtins.input", return_value="n") as ask,
        ):
            code = entry._run(ctx, args)
        self.assertEqual(code, 0)
        asked = [call.args[0] for call in ask.call_args_list]
        self.assertTrue(any(QUESTION in text for text in asked), asked)
        assert_private(self, self.off)
        self.assertTrue((self.data / "recall.advisory").exists())


if __name__ == "__main__":
    unittest.main()
