"""Tests for the flag of a call to the muninn command."""

from __future__ import annotations

import json
import unittest

from tests.classify_claude_support import bash, run_claude
from tests.classify_support import codex_meta, function_call, run_codex


class MuninnCallFlagTests(unittest.TestCase):
    """A call to the muninn command carries flag 1."""

    def test_muninn_tool_call_flag1(self) -> None:
        flagged = (
            "muninn search foo",
            "cd /w && muninn open codex:t:1.1",
            "MUNINN_HOME=/tmp/h muninn know list",
            "/Users/x/.local/bin/muninn --version",
            "./bin/muninn stats",
            "python3.13 -I -B -m muninn search q",
            "echo `muninn search q`",
            "x=$(muninn sessions)",
        )
        clean = (
            "cat muninn/classify.py",
            "pytest -q tests/test_muninn.py",
            "ruff check muninn tests",
            "git commit -m 'muninn: fix x'",
            "ls ~/.local/share/muninn/muninn.sqlite",
        )
        for command in flagged + clean:
            with self.subTest(command=command):
                want = 1 if command in flagged else 0
                args = '{"cmd":' + json.dumps(command) + "}"
                codex = run_codex(
                    [codex_meta(), function_call(1, "exec_command", args)]
                )
                self.assertEqual(codex[0][0].flags, want)
                claude = run_claude([bash(command)])
                self.assertEqual(claude[0].flags, want)
