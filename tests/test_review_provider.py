"""Check provider argv and decoding without any model call."""

from __future__ import annotations

import json
import os
import shlex
import stat
import tempfile
import unittest
from itertools import pairwise
from pathlib import Path
from unittest import mock

from muninn import review_prompt
from muninn import review_provider_claude as claude
from muninn import review_provider_codex as codex
from muninn.review_settings import Settings

SETTINGS = Settings(model="sonnet", effort="low")
LAUNCHER = shlex.quote(str(review_prompt.LAUNCHER))
READ = f"{LAUNCHER} search zebra"


def _envelope(**over: object) -> bytes:
    """Return a Claude result envelope with fields overridden."""
    body: dict[str, object] = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "structured_output": {"b": 1, "a": 2},
    }
    return json.dumps(body | over).encode()


def _wrapped(script: str, shell: str = "/bin/zsh", flag: str = "-lc") -> str:
    """Return a command as Codex reports it, inside its shell."""
    return shlex.join([shell, flag, script])


def _stream(*items: dict[str, object]) -> bytes:
    """Return a Codex stream of these items and then an answer."""
    said = {"type": "agent_message", "text": '{"a":2}'}
    lines = [{"type": "item.completed", "item": x} for x in (*items, said)]
    return "\n".join(json.dumps(x) for x in lines).encode()


def _ran(command: object) -> dict[str, object]:
    """Return the item of one command run."""
    return {"type": "command_execution", "command": command}


class ClaudeTests(unittest.TestCase):
    """Claude argv and envelope decoding."""

    def test_argv_is_exact(self) -> None:
        got = claude.argv(SETTINGS, "{}", "/x/claude", Path("/w"))
        self.assertEqual(
            got[:6],
            (
                "/x/claude",
                "-p",
                "--json-schema",
                "{}",
                "--output-format",
                "json",
            ),
        )
        self.assertIn(("--tools", "Bash"), list(pairwise(got)))
        self.assertIn(("--setting-sources", ""), list(pairwise(got)))
        self.assertIn("--no-session-persistence", got)
        self.assertEqual(got[-4:], ("--model", "sonnet", "--effort", "low"))

    def test_decode_success_is_canonical(self) -> None:
        self.assertEqual(claude.decode(_envelope(), 100), b'{"a":2,"b":1}')

    def test_decode_rejects_bad_envelopes(self) -> None:
        with self.assertRaisesRegex(ValueError, "cli_failed"):
            claude.decode(_envelope(is_error=True), 1000)
        for raw in (
            _envelope(subtype="error"),
            _envelope(structured_output="text"),
            b"[]",
            b"not json",
        ):
            with self.assertRaises(ValueError) as ctx:
                claude.decode(raw, 1000)
            self.assertEqual(str(ctx.exception), "invalid_native_output")

    def test_decode_limit(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            claude.decode(_envelope(), 10)
        self.assertEqual(str(ctx.exception), "output_limit")

    def test_find_executable_falls_back_to_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / ".local" / "bin" / "claude"
            exe.parent.mkdir(parents=True)
            exe.write_text("#!/bin/sh\n")
            exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
            with mock.patch.dict(os.environ, {"HOME": tmp, "PATH": ""}):
                self.assertEqual(claude.find_executable(), str(exe))


class CodexTests(unittest.TestCase):
    """Codex argv and JSONL decoding."""

    def assert_refused(self, raw: bytes) -> None:
        """Require the refusal code for this stream."""
        with self.assertRaises(ValueError) as ctx:
            codex.decode(raw, 1000)
        self.assertEqual(str(ctx.exception), "rejected_validation")

    def test_argv_is_exact(self) -> None:
        got = codex.argv(SETTINGS, "{}", "codex", Path("/r/work"))
        self.assertEqual(
            got,
            (
                "codex",
                "exec",
                "--ephemeral",
                "--ignore-user-config",
                "--ignore-rules",
                "--sandbox",
                "read-only",
                "--skip-git-repo-check",
                "-C",
                "/r/work",
                "--output-schema",
                "/r/schema.json",
                "--json",
                "--model",
                "sonnet",
                "-c",
                "model_reasoning_effort=low",
                "-c",
                'web_search="disabled"',
                "-c",
                "sandbox_workspace_write.network_access=false",
                "-",
            ),
        )

    def test_decode_final_message(self) -> None:
        lines = [
            {"type": "thread.started", "thread_id": "t"},
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": '{"b":1,"a":2}'},
            },
        ]
        raw = "\n".join(json.dumps(x) for x in lines).encode()
        self.assertEqual(codex.decode(raw, 1000), b'{"a":2,"b":1}')

    def test_decode_rejects_commands_alone_and_missing_message(self) -> None:
        tool = json.dumps(
            {"type": "item.completed", "item": _ran(_wrapped(READ))}
        ).encode()
        for raw in (tool, b'{"type":"turn.started"}'):
            with self.assertRaises(ValueError) as ctx:
                codex.decode(raw, 1000)
            self.assertEqual(str(ctx.exception), "invalid_native_output")

    def test_decode_passes_read_commands(self) -> None:
        reference = "codex:t:2.1"
        for command in (
            READ,
            _wrapped(READ),
            _wrapped(READ, "bash"),
            _wrapped(READ, "/bin/bash"),
            _wrapped(READ, "/usr/bin/zsh"),
            _wrapped(READ, "/opt/homebrew/bin/zsh"),
            _wrapped(READ, "/bin/sh", "-c"),
            _wrapped(f"{LAUNCHER} session t"),
            _wrapped(f"{LAUNCHER} open {reference} --context 3"),
            _wrapped(f"{LAUNCHER} quote-check {reference} 'use zebra'"),
        ):
            with self.subTest(command=command):
                raw = _stream(_ran(command))
                self.assertEqual(codex.decode(raw, 1000), b'{"a":2}')

    def test_decode_refuses_other_commands(self) -> None:
        for command in (
            "cat notes.txt",
            _wrapped("cat notes.txt"),
            _wrapped(f"cat {LAUNCHER}"),
            _wrapped(f"{LAUNCHER} erase --event codex:t:2.1 --yes"),
            _wrapped(f"{READ}; cat notes.txt"),
            _wrapped(f"{READ}\ncat notes.txt"),
            f"{READ} && cat notes.txt",
            _wrapped(f"{LAUNCHER} search /etc/*"),
            _wrapped(_wrapped(READ)),
            _wrapped(READ) + " extra",
            _wrapped(READ, "/tmp/zsh"),
            _wrapped(READ, "/usr/bin/env"),
            _wrapped("cat notes.txt", "/opt/homebrew/bin/zsh"),
            _wrapped(READ, "/opt/homebrew/bin/bash"),
            _wrapped(READ, "/opt/homebrew/bin/env"),
            _wrapped(READ, "/opt/homebrew/zsh"),
            _wrapped(READ, "/tmp/opt/homebrew/bin/zsh"),
            _wrapped(READ, "/opt/homebrew/bin/../bin/zsh"),
            _wrapped(READ, flag="-ic"),
            "cat 'notes",
            _wrapped("cat 'notes"),
            "",
            None,
        ):
            with self.subTest(command=command):
                self.assert_refused(_stream(_ran(command)))

    def test_decode_refuses_a_command_run_without_a_command(self) -> None:
        self.assert_refused(_stream({"type": "command_execution"}))

    def test_one_refused_command_among_reads_refuses(self) -> None:
        good = _ran(_wrapped(READ))
        bad = _ran(_wrapped("cat notes.txt"))
        self.assert_refused(_stream(good, bad, good))

    def test_a_started_command_is_checked_too(self) -> None:
        line = {"type": "item.started", "item": _ran("cat notes.txt")}
        raw = json.dumps(line).encode() + b"\n" + _stream()
        self.assert_refused(raw)

    def test_refused_command_without_an_answer_is_a_refusal(self) -> None:
        line = {"type": "item.completed", "item": _ran("cat notes.txt")}
        self.assert_refused(json.dumps(line).encode())


if __name__ == "__main__":
    unittest.main()
