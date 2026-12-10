"""Each call of the live tool has the limits of a safe headless session."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from functools import cache
from itertools import pairwise
from pathlib import Path

from tests.test_relevance_live import (
    CLOSE_TAG,
    FORBIDDEN,
    HOOKS,
    LIMITS,
    MODES,
    OPEN_TAG,
    PROVIDERS,
    calls,
    live_runs,
    parsed,
    real,
    write_fake,
)
from tests.test_relevance_measure import CANARY, ROOT, base_env, make_home

SLOW_LIMIT = 2


@cache
def slow_run() -> subprocess.CompletedProcess[str]:
    """Run the live tool with a fake command that is slower than the limit.

    Returns:
        The finished process of the run with ``--timeout 1``.
    """
    with tempfile.TemporaryDirectory() as text:
        raw = Path(text)
        home, roots = make_home(raw)
        fake = write_fake(raw)
        env = base_env(raw) | {
            "FAKE_CLAUDE_LOG": str(raw / "calls.jsonl"),
            "FAKE_CLAUDE_SLEEP": "30",
        }
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "tools.relevance_live",
                "--home",
                str(home),
                "--roots",
                roots,
                "--split",
                "all",
                "--limit",
                str(SLOW_LIMIT),
                "--claude-bin",
                str(fake),
                "--timeout",
                "1",
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )


class LiveCallTests(unittest.TestCase):
    """The logged calls of the fake ``claude`` command."""

    def test_slow_sessions_stop_and_count_as_errors(self) -> None:
        done = slow_run()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip().count("\n"), 0)
        out = json.loads(done.stdout)
        self.assertEqual(out["meta"]["timeout"], 1)
        self.assertGreaterEqual(out["meta"]["errors"], 1)
        self.assertLessEqual(out["meta"]["errors"], SLOW_LIMIT)
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                self.assertEqual(out[provider]["cases"], 0)
        self.assertNotIn(CANARY, done.stdout + done.stderr)

    def test_each_call_is_a_headless_opus_medium_session(self) -> None:
        self.assertGreater(len(calls()), 0)
        for record in calls():
            argv = record["argv"]
            with self.subTest(argv=argv[:3]):
                self.assertIn("-p", argv)
                self.assertIn("--no-session-persistence", argv)
                self.assertIn("--verbose", argv)
                pairs = list(pairwise(argv))
                self.assertIn(("--model", "opus"), pairs)
                self.assertIn(("--effort", "medium"), pairs)
                self.assertIn(("--output-format", "stream-json"), pairs)

    def test_each_call_has_the_tool_limits(self) -> None:
        self.assertGreater(len(calls()), 0)
        for record in calls():
            argv = record["argv"]
            pairs = list(pairwise(argv))
            with self.subTest(argv=argv[:3]):
                for pair in LIMITS:
                    self.assertIn(pair, pairs)
                self.assertIn("--strict-mcp-config", argv)
                for flag in FORBIDDEN:
                    self.assertNotIn(flag, argv)
                for arg in argv:
                    self.assertNotIn("bypassPermissions", arg)

    def test_settings_hold_only_the_work_copy_hooks(self) -> None:
        binary = real(ROOT / "bin" / "muninn")
        self.assertGreater(len(calls()), 0)
        for record in calls():
            settings = record["settings"]
            with self.subTest(argv=record["argv"][:3]):
                self.assertIsInstance(settings, dict)
                self.assertEqual(set(settings), {"hooks"})
                hooks = settings["hooks"]
                self.assertEqual(set(hooks), set(HOOKS))
                for event, tail in HOOKS.items():
                    entries = [
                        hook
                        for group in hooks[event]
                        for hook in group["hooks"]
                    ]
                    self.assertGreater(len(entries), 0)
                    for hook in entries:
                        self.assertEqual(hook["type"], "command")
                        head, _, rest = hook["command"].partition(" hook ")
                        self.assertEqual(real(head), binary)
                        self.assertEqual(f"hook {rest}", tail)

    def test_each_session_uses_a_temp_copy_of_the_store(self) -> None:
        runs = live_runs()
        self.assertGreater(len(calls()), 0)
        for record in calls():
            home = real(record["home"])
            with self.subTest(home=home):
                self.assertTrue(record["store"])
                self.assertNotEqual(home, runs["store_home"])
                self.assertNotEqual(home, runs["caller_home"])
                self.assertFalse(home.startswith(real(ROOT) + os.sep))

    def test_work_copy_bin_comes_first_in_path(self) -> None:
        self.assertGreater(len(calls()), 0)
        for record in calls():
            first = record["path"].split(os.pathsep)[0]
            self.assertEqual(real(first), real(ROOT / "bin"))

    def test_each_session_runs_in_an_empty_folder(self) -> None:
        root = real(ROOT)
        self.assertGreater(len(calls()), 0)
        for record in calls():
            cwd = real(record["cwd"])
            with self.subTest(cwd=cwd):
                self.assertEqual(record["listing"], [])
                self.assertNotEqual(cwd, root)
                self.assertFalse(cwd.startswith(root + os.sep))

    def test_prompt_goes_on_stdin_not_in_arguments(self) -> None:
        self.assertGreater(len(calls()), 0)
        for record in calls():
            with self.subTest(argv=record["argv"][:3]):
                self.assertIn(CANARY, record["stdin"])
                for arg in record["argv"]:
                    self.assertNotIn(CANARY, arg)

    def test_advisory_adds_no_recall_block(self) -> None:
        advisory = live_runs()["advisory_calls"]
        self.assertGreater(len(advisory), 0)
        for record in advisory:
            self.assertNotIn("<muninn-recall>", record["stdin"])

    def test_recall_on_adds_the_top_hit_block(self) -> None:
        runs = live_runs()
        advisory = runs["advisory_calls"]
        recall = runs["recall_calls"]
        self.assertEqual(len(advisory), len(recall))
        added = 0
        for plain, extra in zip(advisory, recall, strict=True):
            prompt = plain["stdin"]
            text = extra["stdin"]
            with self.subTest(index=added):
                if text == prompt:
                    continue
                self.assertTrue(text.startswith(prompt + OPEN_TAG))
                self.assertTrue(text.rstrip().endswith(CLOSE_TAG))
                block = text[len(prompt + OPEN_TAG) :]
                self.assertGreater(len(block.strip()), len(CLOSE_TAG))
                added += 1
        self.assertGreaterEqual(added, 1)

    def test_calls_match_the_cases(self) -> None:
        runs = live_runs()
        keys = ("advisory_calls", "recall_calls")
        for mode, key in zip(MODES, keys, strict=True):
            cases = sum(parsed(mode)[p]["cases"] for p in PROVIDERS)
            with self.subTest(mode=mode):
                self.assertEqual(len(runs[key]), cases)


if __name__ == "__main__":
    unittest.main()
