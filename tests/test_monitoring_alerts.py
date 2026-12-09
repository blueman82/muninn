"""The alert line of the prompt and start hooks, and the doctor checks."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

from muninn import cli, hook, obs
from muninn.hook_retrieval import RECALL_OFF, advisory_output
from muninn.obs_status import DATA_FILES
from tests.cli_support import CliCase, fake_run
from tests.test_ingest import TID

Done = subprocess.CompletedProcess[bytes]
Runner = Callable[[Sequence[object]], Done]
Checks = dict[str, dict[str, Any]]

PROMPT: dict[str, object] = {"prompt": "how does the poller work"}
LINE = "muninn alerts: poller_stale"
METRICS_JOB = "/com.muninn.metrics"
SKIP = ("MUNINN_", "CLAUDE_CODE_SESSION", "CODEX_")


def write_private(path: Path, data: str) -> None:
    """Write a text file with mode 0600.

    Args:
        path: The file to write.
        data: The text of the file.
    """
    path.write_text(data)
    path.chmod(0o600)


def monitor(home: Path, codes: object, age: float = 60.0) -> None:
    """Turn monitoring on and write an ``alerts.json`` of a given age.

    Args:
        home: The data dir.
        codes: The value of the ``alerts`` key.
        age: The age of the ``at`` time in seconds.
    """
    write_private(home / "monitoring.on", "")
    body = {"at": time.time() - age, "alerts": codes}
    write_private(home / "alerts.json", json.dumps(body))


def clear(home: Path) -> None:
    """Remove the monitoring files from the data dir.

    Args:
        home: The data dir.
    """
    for name in ("monitoring.on", "alerts.json"):
        path = home / name
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            path.rmdir()


def clean_environ() -> dict[str, str]:
    """Copy the process environment without the Muninn and session keys.

    Returns:
        The copy.
    """
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(SKIP)
    }


def result(name: str, ok: bool | None, detail: str) -> dict[str, object]:
    """Build the doctor result of a check at the level ``warn``.

    Args:
        name: The name of the check.
        ok: The expected ``ok`` value.
        detail: The expected detail.

    Returns:
        The result as doctor prints it.
    """
    return {"check": name, "ok": ok, "level": "warn", "detail": detail}


class HookAlertTests(unittest.TestCase):
    """The prompt and start hooks show the active alert codes."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home = self.tmp / "data"
        self.home.mkdir(mode=0o700)
        self.env = {"MUNINN_HOME": str(self.home)}

    def prompt(self, provider: str = "claude") -> dict[str, object]:
        """Run the prompt hook on an ordinary prompt.

        Args:
            provider: The provider of the hook.

        Returns:
            The hook output.
        """
        return hook.prompt_submit(PROMPT, provider, self.env)

    def run_cli(self, raw: bytes) -> tuple[int, str]:
        """Run ``muninn hook prompt --provider claude`` in this process.

        Args:
            raw: The bytes on stdin.

        Returns:
            The exit code and the text on stdout.
        """
        out = io.StringIO()
        env = clean_environ() | self.env
        env["HOME"] = str(self.tmp / "userhome")
        stdin = io.TextIOWrapper(io.BytesIO(raw))
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch("sys.stdin", stdin),
            contextlib.redirect_stdout(out),
        ):
            code = cli.main(["hook", "prompt", "--provider", "claude"])
        return code, out.getvalue()

    def assert_no_line(self) -> None:
        """Check that each file with no active alert keeps the output."""
        want = self.prompt()
        now = time.time()
        cases = [
            "not json",
            "[1]",
            json.dumps({"at": "x", "alerts": ["poller_stale"]}),
            json.dumps({"at": True, "alerts": ["poller_stale"]}),
            json.dumps({"alerts": ["poller_stale"]}),
            json.dumps({"at": now, "alerts": "poller_stale"}),
            json.dumps({"at": now, "alerts": ["free text"]}),
            json.dumps({"at": now, "alerts": []}),
            json.dumps({"at": now, "alerts": ["poller_stale"]}) + " " * 5000,
        ]
        for data in cases:
            with self.subTest(data=data[:60]):
                write_private(self.home / "monitoring.on", "")
                write_private(self.home / "alerts.json", data)
                self.assertEqual(self.prompt(), want)
        clear(self.home)
        with self.subTest("no alerts.json"):
            write_private(self.home / "monitoring.on", "")
            self.assertEqual(self.prompt(), want)
        clear(self.home)
        with self.subTest("monitoring off"):
            monitor(self.home, ["poller_stale"])
            (self.home / "monitoring.on").unlink()
            self.assertEqual(self.prompt(), want)
        clear(self.home)

    def test_the_data_dir_knows_the_monitoring_files(self) -> None:
        self.assertLessEqual({"alerts.json", "monitoring.on"}, DATA_FILES)

    def test_recall_off_still_shows_the_line(self) -> None:
        write_private(self.home / RECALL_OFF, "")
        monitor(self.home, ["poller_stale"])
        for provider in ("claude", "codex"):
            with self.subTest(provider):
                self.assertEqual(
                    self.prompt(provider), {"systemMessage": LINE}
                )

    def test_advisory_output_gets_the_line_too(self) -> None:
        monitor(self.home, ["poller_stale"])
        want = advisory_output(PROMPT) | {"systemMessage": LINE}
        for provider in ("claude", "codex"):
            with self.subTest(provider):
                self.assertEqual(self.prompt(provider), want)

    def test_empty_and_slash_prompts_get_the_line(self) -> None:
        monitor(self.home, ["poller_stale"])
        for payload in ({"prompt": "/help"}, {"prompt": " "}, {}):
            with self.subTest(payload=payload):
                out = hook.prompt_submit(payload, "claude", self.env)
                self.assertEqual(out, {"systemMessage": LINE})

    def test_a_subagent_prompt_gets_the_line_but_no_start(self) -> None:
        def yes(*args: object, **kwargs: object) -> bool:
            return True

        monitor(self.home, ["poller_stale"])
        with mock.patch.object(hook, "_subagent", yes):
            for provider in ("claude", "codex"):
                with self.subTest(provider):
                    out = self.prompt(provider)
                    self.assertEqual(out, {"systemMessage": LINE})
                    start = hook.session_start({}, provider, self.env)
                    self.assertEqual(start, {})

    def test_codes_keep_the_rule_order_and_drop_unknown_values(self) -> None:
        write_private(self.home / RECALL_OFF, "")
        codes = ["hook_slow", "Free text", "poller_stale", 7, "poller_stale"]
        monitor(self.home, codes)
        line = "muninn alerts: poller_stale, hook_slow"
        self.assertEqual(self.prompt(), {"systemMessage": line})

    def test_an_old_file_shows_monitor_stale(self) -> None:
        write_private(self.home / RECALL_OFF, "")
        stale = {"systemMessage": "muninn alerts: monitor_stale"}
        for codes in (["poller_stale"], []):
            with self.subTest(codes=codes):
                monitor(self.home, codes, age=600.0)
                self.assertEqual(self.prompt(), stale)

    def test_no_active_alert_keeps_the_advisory_output(self) -> None:
        self.assertEqual(self.prompt(), advisory_output(PROMPT))
        self.assert_no_line()

    def test_no_active_alert_keeps_the_empty_output(self) -> None:
        write_private(self.home / RECALL_OFF, "")
        self.assertEqual(self.prompt(), {})
        self.assert_no_line()

    def test_a_link_or_a_folder_shows_no_line(self) -> None:
        write_private(self.home / RECALL_OFF, "")
        target = self.tmp / "elsewhere.json"
        body = {"at": time.time(), "alerts": ["poller_stale"]}
        write_private(target, json.dumps(body))
        write_private(self.home / "monitoring.on", "")
        write_private(self.home / "alerts.json", json.dumps(body))
        self.assertEqual(self.prompt(), {"systemMessage": LINE})
        (self.home / "alerts.json").unlink()
        (self.home / "alerts.json").symlink_to(target)
        self.assertEqual(self.prompt(), {})
        clear(self.home)
        write_private(self.home / "monitoring.on", "")
        (self.home / "alerts.json").mkdir()
        self.assertEqual(self.prompt(), {})

    def test_the_disable_switch_still_wins(self) -> None:
        monitor(self.home, ["poller_stale"])
        env = self.env | {"MUNINN_HOOK_DISABLE": "1"}
        self.assertEqual(hook.prompt_submit(PROMPT, "claude", env), {})
        self.assertEqual(hook.session_start({}, "claude", env), {})

    def test_cursor_gets_no_line(self) -> None:
        monitor(self.home, ["poller_stale"])
        shown = hook.prompt_submit(PROMPT, "claude", self.env)
        self.assertEqual(shown.get("systemMessage"), LINE)
        start = hook.session_start({}, "claude", self.env)
        self.assertIn(LINE, str(start.get("systemMessage")))
        start = hook.session_start({}, "cursor", self.env)
        prompt = hook.prompt_submit(PROMPT, "cursor", self.env)
        self.assertNotIn("muninn alerts", json.dumps([start, prompt]))

    def test_the_trace_gets_no_new_key(self) -> None:
        write_private(self.home / RECALL_OFF, "")
        before: dict[str, object] = {}
        hook.prompt_submit(PROMPT, "claude", self.env, trace=before)
        monitor(self.home, ["poller_stale"])
        after: dict[str, object] = {}
        out = hook.prompt_submit(PROMPT, "claude", self.env, trace=after)
        self.assertEqual(out, {"systemMessage": LINE})
        self.assertEqual(after, before)

    def test_start_puts_the_line_before_the_status(self) -> None:
        for provider in ("claude", "codex"):
            with self.subTest(provider):
                clear(self.home)
                before: dict[str, object] = {}
                was = hook.session_start({}, provider, self.env, trace=before)
                monitor(self.home, ["poller_stale"])
                after: dict[str, object] = {}
                out = hook.session_start({}, provider, self.env, trace=after)
                want = f"{LINE}\n{was.pop('systemMessage')}"
                self.assertEqual(out.pop("systemMessage"), want)
                self.assertEqual(out, was)
                self.assertEqual(after, before)

    def test_the_cli_prints_compact_json(self) -> None:
        write_private(self.home / RECALL_OFF, "")
        raw = json.dumps(PROMPT).encode()
        self.assertEqual(self.run_cli(raw), (0, "{}\n"))
        monitor(self.home, ["poller_stale"])
        want = '{"systemMessage":"muninn alerts: poller_stale"}\n'
        self.assertEqual(self.run_cli(raw), (0, want))
        self.assertEqual(self.run_cli(b"not json"), (0, want))
        (self.home / "alerts.json").write_bytes(b"\xff\xfe{")
        self.assertEqual(self.run_cli(raw), (0, "{}\n"))
        (self.home / "alerts.json").unlink()
        self.assertEqual(self.run_cli(raw), (0, "{}\n"))

    def test_the_cli_keeps_the_advisory_bytes(self) -> None:
        raw = json.dumps(PROMPT).encode()
        body = json.dumps(advisory_output(PROMPT), separators=(",", ":"))
        self.assertEqual(self.run_cli(raw), (0, body + "\n"))
        write_private(self.home / "monitoring.on", "")
        write_private(self.home / "alerts.json", "not json")
        self.assertEqual(self.run_cli(raw), (0, body + "\n"))


class StoreAlertTests(CliCase):
    """The start hook and doctor on a real store."""

    def setUp(self) -> None:
        super().setUp()
        self.calls: list[list[str]] = []
        self.session(TID, "hello", "hi")
        self.assertEqual(self.muninn("ingest")[0], 0)

    def doctor(self, run: Runner | None = None) -> tuple[int, Checks]:
        """Run ``muninn doctor`` with a fake launchctl and ps.

        Args:
            run: The fake for ``obs.run``. None gives a healthy job.

        Returns:
            The exit code and each check by its name.
        """
        fake = run or fake_run()
        self.calls = []

        def record(argv: Sequence[object]) -> Done:
            self.calls.append([str(arg) for arg in argv])
            return fake(argv)

        with mock.patch.object(obs, "run", record):
            code, out, _ = self.muninn("doctor")
        checks = {check["check"]: check for check in out["checks"]}
        return code, checks

    def test_start_with_no_text_shows_only_the_line(self) -> None:
        def empty(*args: object, **kwargs: object) -> str:
            return ""

        payload = {"cwd": str(self.repo)}
        with mock.patch.object(hook, "_start_block", empty):
            for provider in ("claude", "codex"):
                clear(self.home)
                was = hook.session_start(payload, provider, self.env)
                monitor(self.home, ["poller_stale"])
                out = hook.session_start(payload, provider, self.env)
                self.assertEqual((was, out), ({}, {"systemMessage": LINE}))

    def test_start_with_a_block_adds_the_line_first(self) -> None:
        payload = {"cwd": str(self.repo)}
        was = hook.session_start(payload, "claude", self.env)
        self.assertIn("hookSpecificOutput", was)
        monitor(self.home, ["poller_stale"])
        out = hook.session_start(payload, "claude", self.env)
        self.assertIn("hookSpecificOutput", out)
        want = f"{LINE}\n{was['systemMessage']}"
        self.assertEqual(out["systemMessage"], want)

    def test_doctor_with_monitoring_off(self) -> None:
        code, checks = self.doctor()
        self.assertEqual(code, 0)
        want = result("monitor_alerts", True, "off")
        self.assertEqual(checks["monitor_alerts"], want)
        self.assertNotIn("metrics_job", checks)
        jobs = [c for c in self.calls if c[-1].endswith(METRICS_JOB)]
        self.assertEqual(jobs, [])

    def test_doctor_reports_the_active_codes(self) -> None:
        monitor(self.home, ["reads_failing", "poller_stale"])
        code, checks = self.doctor()
        self.assertEqual(code, 0)
        want = result("monitor_alerts", False, "poller_stale,reads_failing")
        self.assertEqual(checks["monitor_alerts"], want)
        want = result("metrics_job", True, "4242")
        self.assertEqual(checks["metrics_job"], want)
        jobs = [c for c in self.calls if c[-1].endswith(METRICS_JOB)]
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0][:2], ["launchctl", "print"])
        for name in ("unexpected_files", "file_modes"):
            self.assertIs(checks[name]["ok"], True)

    def test_doctor_reads_the_age_of_the_file(self) -> None:
        monitor(self.home, [])
        want = result("monitor_alerts", True, "")
        self.assertEqual(self.doctor()[1]["monitor_alerts"], want)
        monitor(self.home, ["poller_stale"], age=600.0)
        want = result("monitor_alerts", False, "monitor_stale")
        self.assertEqual(self.doctor()[1]["monitor_alerts"], want)

    def test_doctor_cannot_read_a_missing_or_broken_file(self) -> None:
        write_private(self.home / "monitoring.on", "")
        want = result("monitor_alerts", None, "alerts_unreadable")
        self.assertEqual(self.doctor()[1]["monitor_alerts"], want)
        write_private(self.home / "alerts.json", "not json")
        self.assertEqual(self.doctor()[1]["monitor_alerts"], want)

    def test_a_failed_metrics_job_is_a_warning(self) -> None:
        monitor(self.home, [])
        fake = fake_run()

        def run(argv: Sequence[object]) -> Done:
            args = [str(arg) for arg in argv]
            if args[-1].endswith(METRICS_JOB):
                return subprocess.CompletedProcess(args, 113, b"", b"")
            return fake(argv)

        code, checks = self.doctor(run)
        self.assertEqual(code, 0)
        want = result("metrics_job", False, "launchctl_failed")
        self.assertEqual(checks["metrics_job"], want)
        self.assertIs(checks["launchd_job"]["ok"], True)
