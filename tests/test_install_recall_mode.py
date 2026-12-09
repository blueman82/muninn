"""Rehearse the prompt mode question of the installer in a temp HOME."""

from __future__ import annotations

import argparse
import dataclasses
import re
import subprocess
import sys
import unittest
from collections.abc import Mapping, Sequence
from pathlib import Path
from unittest import mock

from install import entry
from install import installer as co
from install.context import Ctx, StepFailedError
from tests.installer_support import World, git
from tests.store_support import assert_private

QUESTION = "[a]dvisory or [o]ff (default: {})?"
# The launchctl verbs that start the service.
STARTS = ("kickstart", "bootstrap")


class ModeCase(unittest.TestCase):
    """A temp HOME, and helpers that answer the prompt mode question."""

    def setUp(self) -> None:
        self.w = World(self)
        self.data = self.w.home / ".local/share/muninn"
        self.off = self.data / "recall.off"
        self.advisory = self.data / "recall.advisory"

    def choose(self, ctx: Ctx, answer: str | None) -> mock.Mock:
        """Ask the prompt mode question and keep the answer in ``ctx``.

        Args:
            ctx: The context of the install.
            answer: What the person types. None means no terminal.

        Returns:
            The fake ``input``, so a test can read the question.
        """
        tty = answer is not None
        stdin = mock.Mock(isatty=lambda: tty)
        with (
            mock.patch.object(sys, "stdin", stdin),
            mock.patch("builtins.input", return_value=answer or "") as ask,
        ):
            ctx.recall_mode = co.choose_recall_mode(ctx)
        return ask

    def assert_asked(self, ask: mock.Mock, default: str) -> None:
        """Assert one question that names the default mode.

        Args:
            ask: The fake ``input``.
            default: The mode that an empty answer keeps.
        """
        ask.assert_called_once()
        self.assertIn(QUESTION.format(default), ask.call_args.args[0])

    def assert_mode(self, mode: str) -> None:
        """Assert that only the file of one mode is there, with mode 0600.

        Args:
            mode: ``advisory`` or ``off``.
        """
        there, gone = self.advisory, self.off
        if mode == "off":
            there, gone = self.off, self.advisory
        assert_private(self, there)
        self.assertFalse(gone.exists(), gone)
        self.assertFalse(gone.is_symlink(), gone)

    def assert_shown(self, mode: str) -> None:
        """Assert that one printed line names the mode as a whole word.

        Args:
            mode: ``advisory`` or ``off``.
        """
        word = re.compile(rf"\b{mode}\b")
        shown = [line for line in self.w.out if word.search(line)]
        self.assertTrue(shown, self.w.out)


class FreshModeTest(ModeCase):
    """A clean install asks for the mode, with the default advisory."""

    def install(self, ctx: Ctx) -> None:
        """Run a clean install of the repo of the world.

        Args:
            ctx: The context of the install.
        """
        co.install(ctx, self.w.repo, self.w.sha)

    def test_empty_answer_keeps_the_default_advisory(self) -> None:
        ctx = self.w.ctx(fresh=True)
        ask = self.choose(ctx, "")
        self.assert_asked(ask, "advisory")
        self.assert_shown("advisory")
        self.assertEqual(ctx.recall_mode, "advisory")
        self.install(ctx)
        self.assert_mode("advisory")

    def test_answer_o_selects_off(self) -> None:
        ctx = self.w.ctx(fresh=True)
        self.choose(ctx, "o")
        self.assertEqual(ctx.recall_mode, "off")
        self.install(ctx)
        self.assert_mode("off")

    def test_answer_words_and_case_select_the_mode(self) -> None:
        answers = (
            ("o", "off"),
            ("off", "off"),
            (" OFF ", "off"),
            ("a", "advisory"),
            ("Advisory", "advisory"),
            ("", "advisory"),
            ("x", "advisory"),
        )
        for answer, expected in answers:
            with self.subTest(answer=answer):
                ctx = self.w.ctx(fresh=True)
                self.choose(ctx, answer)
                self.assertEqual(ctx.recall_mode, expected)

    def test_closed_terminal_keeps_the_default(self) -> None:
        ctx = self.w.ctx(fresh=True)
        stdin = mock.Mock(isatty=lambda: True)
        with (
            mock.patch.object(sys, "stdin", stdin),
            mock.patch("builtins.input", side_effect=EOFError) as ask,
        ):
            mode = co.choose_recall_mode(ctx)
        ask.assert_called_once()
        self.assertEqual(mode, "advisory")

    def test_no_terminal_asks_nothing_and_keeps_advisory(self) -> None:
        ctx = self.w.ctx(fresh=True)
        ask = self.choose(ctx, None)
        ask.assert_not_called()
        self.assert_shown("advisory")
        self.assertEqual(ctx.recall_mode, "advisory")
        self.install(ctx)
        self.assert_mode("advisory")

    def test_dry_run_asks_nothing_and_makes_no_file(self) -> None:
        ctx = self.w.ctx(fresh=True, dry_run=True)
        ask = self.choose(ctx, "o")
        ask.assert_not_called()
        self.assertEqual(ctx.recall_mode, "advisory")
        self.install(ctx)
        self.assertFalse((self.w.home / ".local/share").exists())
        self.assertNotIn("start with recall off", "\n".join(self.w.out))

    def test_install_with_no_answer_set_makes_the_advisory_file(self) -> None:
        self.install(self.w.ctx(fresh=True))
        self.assert_mode("advisory")
        said = "\n".join(self.w.out)
        self.assertNotIn("Per-prompt recall starts OFF", said)
        self.assertNotIn("adr/0007", said)

    def test_command_asks_before_the_install_and_uses_the_answer(
        self,
    ) -> None:
        ctx = self.w.ctx(fresh=True)
        args = argparse.Namespace(repo=self.w.repo, sha=self.w.sha)
        stdin = mock.Mock(isatty=lambda: True)
        with (
            mock.patch.object(co, "choose_cursor_hooks", return_value=False),
            mock.patch.object(co, "choose_monitoring", return_value=False),
            mock.patch.object(sys, "stdin", stdin),
            mock.patch("builtins.input", return_value="o") as ask,
        ):
            code = entry._run(ctx, args)
        self.assertEqual(code, 0)
        self.assertEqual(ask.call_count, 2)  # the mode, then tool output
        first = ask.call_args_list[0].args[0]
        self.assertIn(QUESTION.format("advisory"), first)
        self.assert_mode("off")


class UpgradeModeTest(ModeCase):
    """An upgrade shows the mode that is there and asks for the mode."""

    def setUp(self) -> None:
        super().setUp()
        w = self.w
        co.install(w.ctx(fresh=True), w.repo, w.sha)
        (w.repo / "bin/note").write_text("v2\n")
        git(w.repo, "add", "-A")
        git(w.repo, "commit", "-qm", "v2")
        self.sha2 = git(w.repo, "rev-parse", "HEAD").decode().strip()

    def start(self, *names: str, dry_run: bool = False) -> Ctx:
        """Leave only the named mode files and build an upgrade context.

        Args:
            *names: The mode files that are there before the upgrade.
            dry_run: Make the context of a dry run.

        Returns:
            The context of the upgrade.
        """
        for path in (self.off, self.advisory):
            path.unlink(missing_ok=True)
        for name in names:
            (self.data / name).touch(0o600)
        self.w.out.clear()
        ctx = self.w.ctx(upgrade=True, dry_run=dry_run)
        return dataclasses.replace(ctx, ts="20261002T000000Z")

    def upgrade(self, ctx: Ctx) -> None:
        """Run the upgrade to the second commit.

        Args:
            ctx: The context of the upgrade.
        """
        co.install(ctx, self.w.repo, self.sha2)

    def mode_files(self) -> list[str]:
        """Return the names of the mode files that are there now."""
        paths = (self.advisory, self.off)
        return [path.name for path in paths if path.exists()]

    def watch_start(self, ctx: Ctx) -> list[list[str]]:
        """Note the mode files when the installer first starts the service.

        Args:
            ctx: The context of the upgrade. Its runner gets a wrapper.

        Returns:
            A list that gets one entry, the names of the mode files.
        """
        seen: list[list[str]] = []
        inner = ctx.run

        def run(
            argv: Sequence[str | Path],
            env: Mapping[str, str] | None = None,
            input: bytes | None = None,
        ) -> subprocess.CompletedProcess[bytes]:
            """Note the mode files at the first start, then run."""
            words = [str(word) for word in argv]
            launchctl = Path(words[0]).name == "launchctl"
            if launchctl and words[1] in STARTS and not seen:
                seen.append(self.mode_files())
            return inner(argv, env=env, input=input)

        ctx.run = run
        return seen

    def fail_upgrade(self, ctx: Ctx) -> list[str]:
        """Run an upgrade that fails at the start of the service.

        Args:
            ctx: The context of the upgrade.

        Returns:
            The names of the mode files at the start of the service.
        """
        self.w.fake.heartbeat = False
        # The old heartbeat must look stale, or the restart seems healthy.
        self.w.fake.clock[0] += 1000
        seen = self.watch_start(ctx)
        with self.assertRaises(StepFailedError):
            self.upgrade(ctx)
        # The installer must reach the start of the service.
        self.assertEqual(len(seen), 1, seen)
        return seen[0]

    def test_off_and_empty_answer_stays_off(self) -> None:
        ctx = self.start("recall.off")
        ask = self.choose(ctx, "")
        self.assert_asked(ask, "off")
        self.assert_shown("off")
        self.assertEqual(ctx.recall_mode, "off")
        self.upgrade(ctx)
        self.assert_mode("off")

    def test_off_and_answer_a_becomes_advisory(self) -> None:
        ctx = self.start("recall.off")
        self.choose(ctx, "a")
        self.assertEqual(ctx.recall_mode, "advisory")
        # The question changes no file. The install step does.
        self.assertTrue(self.off.exists())
        self.assertFalse(self.advisory.exists())
        self.upgrade(ctx)
        self.assert_mode("advisory")

    def test_no_file_and_empty_answer_makes_the_advisory_file(self) -> None:
        ctx = self.start()
        ask = self.choose(ctx, "")
        self.assert_asked(ask, "advisory")
        self.assert_shown("advisory")
        self.upgrade(ctx)
        self.assert_mode("advisory")

    def test_advisory_file_and_answer_o_becomes_off(self) -> None:
        ctx = self.start("recall.advisory")
        ask = self.choose(ctx, "o")
        self.assert_asked(ask, "advisory")
        self.upgrade(ctx)
        self.assert_mode("off")

    def test_both_files_count_as_off_and_one_file_stays(self) -> None:
        ctx = self.start("recall.off", "recall.advisory")
        ask = self.choose(ctx, "")
        self.assert_asked(ask, "off")
        self.upgrade(ctx)
        self.assert_mode("off")

    def test_no_terminal_asks_nothing_and_keeps_off(self) -> None:
        ctx = self.start("recall.off")
        ask = self.choose(ctx, None)
        ask.assert_not_called()
        self.assert_shown("off")
        self.assertEqual(ctx.recall_mode, "off")
        self.upgrade(ctx)
        self.assert_mode("off")

    def test_upgrade_with_no_answer_set_keeps_off(self) -> None:
        ctx = self.start("recall.off")
        self.upgrade(ctx)
        self.assert_mode("off")

    def test_dry_run_asks_nothing_and_changes_no_mode_file(self) -> None:
        ctx = self.start("recall.off", dry_run=True)
        ask = self.choose(ctx, "a")
        ask.assert_not_called()
        self.assertEqual(ctx.recall_mode, "off")
        # A caller can set a different mode. A dry run still writes nothing.
        ctx.recall_mode = "advisory"
        self.upgrade(ctx)
        self.assert_mode("off")

    def test_failed_upgrade_puts_the_off_file_back(self) -> None:
        ctx = self.start("recall.off")
        ctx.recall_mode = "advisory"
        at_start = self.fail_upgrade(ctx)
        # The step changed the files before the start. The rollback undid it.
        self.assertEqual(at_start, ["recall.advisory"])
        self.assert_mode("off")

    def test_failed_upgrade_puts_the_advisory_file_back(self) -> None:
        ctx = self.start("recall.advisory")
        ctx.recall_mode = "off"
        at_start = self.fail_upgrade(ctx)
        self.assertEqual(at_start, ["recall.off"])
        self.assert_mode("advisory")

    def test_failed_upgrade_removes_a_mode_file_that_it_made(self) -> None:
        ctx = self.start()
        ctx.recall_mode = "off"
        at_start = self.fail_upgrade(ctx)
        self.assertEqual(at_start, ["recall.off"])
        self.assertFalse(self.off.exists())
        self.assertFalse(self.advisory.exists())


if __name__ == "__main__":
    unittest.main()
