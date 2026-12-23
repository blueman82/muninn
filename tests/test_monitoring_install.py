"""Rehearse the monitoring question, the flag and the brew question."""

from __future__ import annotations

import contextlib
import io
import os
import plistlib
import re
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from install import entry
from install import installer as co
from install.constants import PRIVATE_UMASK
from install.context import StepFailedError
from tests.monitoring_install_support import (
    BREW_COMMAND,
    BREW_QUESTION,
    CONFIG_FILES,
    FAKE_BREW,
    METRICS,
    MONITOR_QUESTION,
    PASSWORD,
    MonitoringCase,
    has,
    rendered,
)
from tests.store_support import assert_private

ON = {"Monitoring:": "o", "Homebrew": "y"}


class PromptTest(MonitoringCase):
    """The monitoring question follows the prompt mode question."""

    def choose(self, answer: str | None, **kw: Any) -> tuple[bool, mock.Mock]:
        """Ask the monitoring question with one answer.

        Args:
            answer: What the person types. None means no terminal.
            **kw: Extra ``Ctx`` fields, such as ``monitoring``.

        Returns:
            The chosen value and the fake ``input``.
        """
        ctx = self.ctx(fresh=True, **kw)
        tty = answer is not None
        with (
            mock.patch.object(sys, "stdin", mock.Mock(isatty=lambda: tty)),
            mock.patch("builtins.input", return_value=answer or "") as ask,
        ):
            value = co.choose_monitoring(ctx)
        return value, ask

    def turn_on(self) -> None:
        """Make the marker file of monitoring on."""
        self.data.mkdir(parents=True)
        (self.data / "monitoring.on").touch(0o600)

    def test_question_names_the_default_off(self) -> None:
        value, ask = self.choose("")
        self.assertFalse(value)
        ask.assert_called_once()
        self.assertIn(MONITOR_QUESTION.format("off"), ask.call_args.args[0])
        self.assertRegex(self.said(), r"\boff\b")

    def test_question_names_the_default_on(self) -> None:
        self.turn_on()
        value, ask = self.choose("")
        self.assertTrue(value)
        self.assertIn(MONITOR_QUESTION.format("on"), ask.call_args.args[0])
        self.assertRegex(self.said(), r"\bon\b")

    def test_answers_select_on_or_off(self) -> None:
        answers = (
            ("o", True),
            ("on", True),
            (" ON ", True),
            ("f", False),
            ("off", False),
            ("OFF", False),
            ("", False),
            ("x", False),
        )
        for answer, expected in answers:
            with self.subTest(answer=answer):
                self.assertIs(self.choose(answer)[0], expected)

    def test_flag_skips_the_question(self) -> None:
        for flag in (True, False):
            other = "f" if flag else "o"
            with self.subTest(flag=flag):
                value, ask = self.choose(other, monitoring=flag)
                self.assertIs(value, flag)
                ask.assert_not_called()

    def test_no_terminal_keeps_the_current_value(self) -> None:
        value, ask = self.choose(None)
        self.assertFalse(value)
        ask.assert_not_called()
        self.turn_on()
        value, ask = self.choose(None)
        self.assertTrue(value)
        ask.assert_not_called()

    def test_dry_run_asks_nothing(self) -> None:
        value, ask = self.choose("o", dry_run=True)
        self.assertFalse(value)
        ask.assert_not_called()

    def test_closed_terminal_keeps_the_current_value(self) -> None:
        ctx = self.ctx(fresh=True)
        stdin = mock.Mock(isatty=lambda: True)
        for error in (EOFError, OSError):
            with (
                self.subTest(error=error.__name__),
                mock.patch.object(sys, "stdin", stdin),
                mock.patch("builtins.input", side_effect=error) as ask,
            ):
                self.assertFalse(co.choose_monitoring(ctx))
                ask.assert_called_once()


class FlagTest(unittest.TestCase):
    """The flag ``--monitoring`` sets the value with no question."""

    BASE = ("--repo", "/x", "--sha", "f" * 40, "--fresh")

    def test_parser_accepts_on_and_off(self) -> None:
        for value in ("on", "off"):
            args = entry.parser().parse_args(
                [*self.BASE, "--monitoring", value]
            )
            self.assertEqual(args.monitoring, value)
        self.assertIsNone(entry.parser().parse_args(self.BASE).monitoring)

    def test_parser_refuses_another_value(self) -> None:
        argv = [*self.BASE, "--monitoring", "maybe"]
        err = io.StringIO()
        with (
            contextlib.redirect_stderr(err),
            self.assertRaises(SystemExit),
        ):
            entry.parser().parse_args(argv)
        self.assertIn("--monitoring", err.getvalue())
        self.assertIn("invalid choice", err.getvalue())

    def test_command_line_flag_reaches_the_context(self) -> None:
        self.addCleanup(os.umask, os.umask(PRIVATE_UMASK))
        home = Path("/nonexistent-muninn-home")
        cases = (("on", True), ("off", False), (None, None))
        for value, expected in cases:
            argv = [*self.BASE, "--check", "--home", str(home)]
            if value is not None:
                argv += ["--monitoring", value]
            with (
                self.subTest(value=value),
                mock.patch.object(entry, "_run", return_value=0) as run,
            ):
                self.assertEqual(entry.install_main(argv), 0)
                self.assertIs(run.call_args.args[0].monitoring, expected)


class OffTest(MonitoringCase):
    """With monitoring off, an install adds no file, job or listener."""

    def test_off_install_adds_no_file_job_or_listener(self) -> None:
        code, asked = self.run_entry(self.ctx(fresh=True), None)
        self.assertEqual(code, 0)
        self.assertEqual(asked, [])
        self.assert_no_monitoring()
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.fake.brew, [])
        lib = self.home / ".local/lib/muninn"
        found = [
            path
            for path in self.home.rglob("*")
            if not path.is_relative_to(lib)
            and ("metrics" in path.name or "monitoring" in path.name)
        ]
        self.assertEqual(found, [])

    def test_explicit_off_asks_no_brew_question(self) -> None:
        ctx = self.ctx(fresh=True)
        code, asked = self.run_entry(ctx, {"Monitoring:": "f"})
        self.assertEqual(code, 0)
        self.assertTrue(has(asked, MONITOR_QUESTION.format("off")))
        self.assertFalse(has(asked, BREW_QUESTION))
        self.assertNotIn(BREW_COMMAND, self.said())
        self.assert_no_monitoring()
        self.assertEqual(self.fake.brew, [])

    def test_turning_off_removes_the_job_and_the_markers(self) -> None:
        self.fresh(True)
        (self.data / "alerts.json").write_bytes(b'{"at": 1, "codes": []}')
        self.upgrade(False)
        self.assert_no_monitoring()
        self.assertTrue(any(c[1] == "bootout" for c in self.fake.calls))
        for rel in (*CONFIG_FILES, PASSWORD):
            self.assertTrue((self.folder / rel).is_file(), rel)


class OnTest(MonitoringCase):
    """With monitoring on, an install loads the job and writes the files."""

    def test_on_install_writes_the_marker_and_loads_the_job(self) -> None:
        self.fresh(True)
        assert_private(self, self.data / "monitoring.on")
        self.assertEqual(self.plist.stat().st_mode & 0o777, 0o644)
        job = plistlib.loads(self.plist.read_bytes())
        self.assertEqual(job["Label"], METRICS)
        lib = self.home / ".local/lib/muninn"
        program = job["ProgramArguments"][0]
        self.assertEqual(program, f"{lib}/current/bin/muninn")
        self.assertTrue(self.fake.loaded)
        self.assertTrue(any(c[1] == "bootstrap" for c in self.fake.calls))
        self.assertFalse((self.data / "alerts.json").exists())

    def test_on_install_writes_private_config_files(self) -> None:
        self.fresh(True)
        assert_private(self, self.folder, directory=True)
        for rel in CONFIG_FILES:
            with self.subTest(rel=rel):
                path = self.folder / rel
                assert_private(self, path)
                assert_private(self, path.parent, directory=True)
                self.assertEqual(path.read_bytes(), rendered(self.home, rel))
        password = self.folder / PASSWORD
        assert_private(self, password)
        self.assertRegex(password.read_text(), r"\A[A-Za-z0-9_-]{32}\Z")

    def test_password_stays_out_of_output_and_grafana_ini(self) -> None:
        self.fresh(True)
        password = (self.folder / PASSWORD).read_text()
        self.assertNotIn(password, self.said())
        self.assertIn(str(self.folder / PASSWORD), self.said())
        for rel in CONFIG_FILES:
            self.assertNotIn(password, (self.folder / rel).read_text(), rel)

    def test_password_stays_out_of_the_install_log(self) -> None:
        ctx = self.ctx(fresh=True, monitoring=True)
        log = self.home / ".local/lib/muninn/install.log"
        ctx.log_path = log
        co.install(ctx, self.w.repo, self.w.sha)
        password = (self.folder / PASSWORD).read_text()
        self.assertTrue(log.is_file())
        self.assertNotIn(password, log.read_text())

    def test_wrong_metrics_plist_fails_the_install(self) -> None:
        source = self.w.repo / f"launchd/{METRICS}.plist"
        old = f"<string>{METRICS}</string>"
        text = source.read_text().replace(old, "<string>com.other</string>")
        source.write_text(text)
        self.w.sha = self.commit("wrong label")
        with self.assertRaises(StepFailedError):
            self.fresh(True)
        self.assertFalse(self.plist.exists())
        self.assertFalse(self.fake.loaded)
        self.assertFalse(any(c[1] == "bootstrap" for c in self.fake.calls))


class BrewTest(MonitoringCase):
    """The installer asks before it runs brew, and brew cannot fail it."""

    def test_yes_on_a_terminal_runs_brew_once(self) -> None:
        code, asked = self.run_entry(self.ctx(fresh=True), ON)
        self.assertEqual(code, 0)
        self.assertTrue(self.fake.loaded)
        tool = next(i for i, q in enumerate(asked) if "tool output" in q)
        monitor = next(i for i, q in enumerate(asked) if "Monitoring:" in q)
        self.assertLess(tool, monitor)
        self.assertTrue(has(asked, BREW_QUESTION))
        self.assertIn(BREW_COMMAND, self.said())
        argv = [FAKE_BREW, "install", "prometheus", "grafana"]
        self.assertEqual(self.fake.brew, [argv])

    def test_only_yes_runs_brew(self) -> None:
        self.fresh(True)
        answers = (("", 0), ("n", 0), ("x", 0), ("Y", 1), ("yes", 1))
        for answer, runs in answers:
            with self.subTest(answer=answer):
                self.fake.brew.clear()
                ask = self.offer(answer)
                ask.assert_called_once()
                self.assertIn(BREW_QUESTION, ask.call_args.args[0])
                self.assertEqual(len(self.fake.brew), runs)

    def test_question_comes_only_when_a_tool_is_missing(self) -> None:
        self.fresh(True)
        cases = (("prometheus",), ("grafana",), ("prometheus", "grafana"))
        for tools in cases:
            with self.subTest(tools=tools):
                self.tools = set(tools)
                self.w.out.clear()
                missing = len(tools) < 2
                self.assertEqual(self.offer("n").called, missing)
                self.assertEqual(BREW_COMMAND in self.said(), missing)
                self.assertIn(str(self.folder / "grafana.ini"), self.said())

    def test_no_terminal_prints_the_command_and_runs_no_brew(self) -> None:
        self.fresh(True)
        self.w.out.clear()
        self.offer(None).assert_not_called()
        said = self.said()
        self.assertIn(BREW_COMMAND, said)
        self.assertIn(str(self.folder / "prometheus.args"), said)
        self.assertIn(str(self.folder / "grafana.ini"), said)
        self.assertEqual(self.fake.brew, [])

    def test_flag_with_no_terminal_asks_nothing(self) -> None:
        ctx = self.ctx(fresh=True, monitoring=True)
        code, asked = self.run_entry(ctx, None)
        self.assertEqual(code, 0)
        self.assertEqual(asked, [])
        self.assertEqual(self.fake.brew, [])
        self.assertIn(BREW_COMMAND, self.said())
        self.assertTrue(self.fake.loaded)

    def test_dry_run_runs_no_brew_and_writes_nothing(self) -> None:
        ctx = self.ctx(fresh=True, dry_run=True, monitoring=True)
        code, asked = self.run_entry(ctx, ON)
        self.assertEqual(code, 0)
        self.assertEqual(asked, [])
        self.assertEqual(self.fake.brew, [])
        self.assertEqual(self.fake.mutations(), [])
        self.assertFalse(self.data.exists())
        self.assertFalse(self.folder.exists())
        self.assertFalse(self.plist.exists())

    def test_check_flag_with_monitoring_on_runs_no_brew(self) -> None:
        argv = ["--repo", "/x", "--sha", "f" * 40, "--fresh", "--check"]
        args = entry.parser().parse_args([*argv, "--monitoring", "on"])
        self.assertTrue(args.dry_run)
        self.assertEqual(args.monitoring, "on")
        ctx = self.ctx(fresh=True, dry_run=args.dry_run, monitoring=True)
        code, asked = self.run_entry(ctx, ON)
        self.assertEqual(code, 0)
        self.assertEqual(asked, [])
        self.assertEqual(self.fake.brew, [])
        self.assertEqual(self.fake.mutations(), [])
        self.assertFalse(self.folder.exists())

    def test_no_file_below_the_homebrew_prefix_is_opened(self) -> None:
        seen: list[str] = []
        real_open, real_os_open = io.open, os.open

        def spy(file: Any, *a: Any, **k: Any) -> Any:
            seen.append(str(file))
            return real_open(file, *a, **k)

        def os_spy(path: Any, *a: Any, **k: Any) -> int:
            seen.append(str(path))
            return real_os_open(path, *a, **k)

        with (
            mock.patch("io.open", side_effect=spy),
            mock.patch("builtins.open", side_effect=spy),
            mock.patch("os.open", side_effect=os_spy),
        ):
            code, asked = self.run_entry(self.ctx(fresh=True), ON)
        self.assertEqual(code, 0)
        self.assertTrue(self.fake.loaded)
        self.assertTrue(has(asked, BREW_QUESTION))
        self.assertEqual(len(self.fake.brew), 1)
        self.assertTrue(seen)
        prefixes = ("/opt/homebrew", "/usr/local/etc", "/usr/local/Cellar")
        below = [p for p in seen if p.startswith(prefixes)]
        self.assertEqual(below, [])

    def test_missing_brew_prints_a_note_and_succeeds(self) -> None:
        self.brew_path = None
        code, _ = self.run_entry(self.ctx(fresh=True), ON)
        self.assertEqual(code, 0)
        self.assertEqual(self.fake.brew, [])
        self.assertIn(BREW_COMMAND, self.said())
        self.assertTrue(self.fake.loaded)
        self.assertTrue((self.data / "monitoring.on").exists())

    def test_failed_brew_prints_the_code_and_succeeds(self) -> None:
        self.fake.brew_rc = 7
        code, _ = self.run_entry(self.ctx(fresh=True), ON)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.fake.brew), 1)
        noted = [
            line
            for line in self.w.out
            if "brew" in line and re.search(r"\b7\b", line)
        ]
        self.assertTrue(noted, self.w.out)
        self.assertTrue(self.fake.loaded)
        self.assertTrue(self.plist.exists())
        self.assertTrue((self.data / "monitoring.on").exists())


if __name__ == "__main__":
    unittest.main()
