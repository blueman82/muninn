"""The prompt hook has two modes, advisory and off, and adds no memory."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import unittest
from typing import Any
from unittest import mock

from muninn import cli, cli_hook, hook_frame, obs, store
from tests import classify_support
from tests.cli_support import CliCase
from tests.hook_support import RecallCase

OFF = "recall.off"
ADVISORY = "recall.advisory"
STATES = ((), (ADVISORY,), (OFF,), (OFF, ADVISORY))
PROVIDERS = ("claude", "codex")
MEMORY = "zebramemorycanary"
EVENT = "zebraeventcanary"
TERMS = "alphaterm betaterm gammaterm deltaterm"
REMOVED = (
    "muninn.hook_recall",
    "muninn.recall_audit",
    "muninn.cli_recall_review",
)
OLD_STORE = "recall-review.sqlite"
A = "K_" + "1" * 32
S1 = "11111111-aaaa-7000-8000-000000000001"
# The advisory instruction, character for character.
HINT = (
    "<muninn-retrieval>\n"
    "For recorded decisions, preferences and rules, run `muninn know search"
    ' "<words>"`; check a K_ ID with `muninn know show --proof K_ID` and'
    " open its cited originals.\n"
    "For what earlier sessions said, tried or built, run `muninn search"
    ' "<words>"`; refine or widen if needed. For what the owner said,'
    " use `--kind prompt`; for assistant reports, use `--kind reply`. Open a"
    " hit with `muninn open REF --context 3`; E_ IDs are not open refs.\n"
    "For the exact words of a file or command output that a session saw,"
    " read `tool_output_hits` in the `search` answer, or use `--kind"
    " tool_output`.\n"
    "Previews only help you navigate: support past claims with opened"
    " originals. If history doesn't matter, skip. If relevant evidence is"
    " missing, say unknown.\n"
    "</muninn-retrieval>"
)
INSTRUCTION: dict[str, object] = {
    "hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": HINT,
    }
}
REVIEW_FIELDS = ("delivery_id", "review_due_batch", "review_error")


class PromptModeTests(RecallCase):
    """The answer of the prompt hook for each set of mode files."""

    def setUp(self) -> None:
        super().setUp()
        # The store has a memory and earlier chat text with the prompt terms.
        self.add(content=f"Decision {MEMORY} on {TERMS}")
        self.talk("old", f"{TERMS} {EVENT}")
        self.talk(
            "told",
            f"{TERMS} {EVENT} again",
            kind="reply",
            role="assistant",
        )
        self.noise(self.repo)

    def mode(self, *names: str) -> None:
        """Leave only the named mode files in the data folder."""
        for name in (OFF, ADVISORY):
            (self.home / name).unlink(missing_ok=True)
        for name in names:
            (self.home / name).touch(0o600)

    def command(self, provider: str) -> str:
        """Run ``muninn hook prompt`` in process and return its output."""
        payload = {
            "hook_event_name": "UserPromptSubmit",
            "cwd": self.scope.project_id,
            "session_id": "sess-now",
            "prompt": TERMS,
        }
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode()))
        output = io.StringIO()
        with (
            mock.patch("sys.stdin", stdin),
            contextlib.redirect_stdout(output),
        ):
            code = cli_hook.hook_main(
                ["prompt", "--provider", provider], self.env
            )
        self.assertEqual(code, 0)
        return output.getvalue()

    def test_no_file_gives_the_advisory_instruction(self) -> None:
        self.mode()
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                self.assertEqual(self.ask(TERMS, provider), INSTRUCTION)

    def test_only_the_advisory_file_gives_the_instruction(self) -> None:
        self.mode(ADVISORY)
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                self.assertEqual(self.ask(TERMS, provider), INSTRUCTION)

    def test_off_file_gives_an_empty_answer(self) -> None:
        for names in ((OFF,), (OFF, ADVISORY)):
            self.mode(*names)
            for provider in PROVIDERS:
                with self.subTest(names=names, provider=provider):
                    self.assertEqual(self.ask(TERMS, provider), {})

    def test_no_mode_adds_memory_text_or_event_text(self) -> None:
        for names in STATES:
            self.mode(*names)
            for provider in PROVIDERS:
                with self.subTest(names=names, provider=provider):
                    text = json.dumps(self.ask(TERMS, provider))
                    self.assertNotIn(MEMORY, text)
                    self.assertNotIn(EVENT, text)

    def test_no_mode_opens_the_store(self) -> None:
        for names in STATES:
            self.mode(*names)
            with (
                self.subTest(names=names),
                mock.patch.object(
                    store, "connect_ro", side_effect=AssertionError
                ) as opened,
            ):
                out = self.ask(TERMS)
                self.assertEqual(opened.call_count, 0)
                self.assertNotIn("systemMessage", out)

    def test_the_instruction_is_the_same_for_each_prompt(self) -> None:
        self.mode()
        self.assertEqual(self.ask("a different question"), INSTRUCTION)
        self.assertEqual(self.ask(TERMS), INSTRUCTION)

    def test_slash_and_empty_prompts_get_nothing(self) -> None:
        self.mode()
        for prompt in ("", "   ", "/compact " + TERMS, None, 5):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.ask(prompt), {})

    def test_subagent_prompt_gets_nothing(self) -> None:
        self.mode()
        sub = self.transcript(
            "sub.jsonl", classify_support.subagent_meta("thr-s")
        )
        self.assertEqual(self.ask(TERMS, "codex", transcript_path=sub), {})
        main = self.transcript(
            "main.jsonl", classify_support.codex_meta("user", "thr-m")
        )
        self.assertEqual(
            self.ask(TERMS, "codex", transcript_path=main), INSTRUCTION
        )

    def test_disable_switch_gives_nothing(self) -> None:
        self.mode()
        env = {"MUNINN_HOOK_DISABLE": "1"}
        self.assertEqual(self.ask(TERMS, env=env), {})

    def test_command_prints_compact_json_in_each_mode(self) -> None:
        for names in STATES:
            self.mode(*names)
            expected = {} if OFF in names else INSTRUCTION
            line = json.dumps(expected, separators=(",", ":")) + "\n"
            for provider in PROVIDERS:
                with self.subTest(names=names, provider=provider):
                    self.assertEqual(self.command(provider), line)


class RemovedCommandTests(CliCase):
    """``muninn recall-review`` is not a command."""

    def test_recall_review_is_a_usage_error(self) -> None:
        calls = (
            ("recall-review",),
            ("recall-review", "--batch", "1"),
            ("recall-review", "--batch", "1", "--ack"),
        )
        for argv in calls:
            with self.subTest(argv=argv):
                code, out, _ = self.muninn(*argv)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
        self.assertFalse((self.home / OLD_STORE).exists())

    def test_a_real_command_still_answers(self) -> None:
        code, out, _ = self.muninn("stats")
        self.assertEqual(code, 0, out)
        self.assertIsInstance(out, dict)


class RemovedCodeTests(unittest.TestCase):
    """The code of automatic recall and of its review is gone."""

    def test_removed_modules_do_not_exist(self) -> None:
        for name in REMOVED:
            with self.subTest(name=name):
                self.assertIsNone(importlib.util.find_spec(name))


class CallLogTests(RecallCase):
    """The call log has no field of the removed review."""

    def test_call_log_drops_the_review_fields(self) -> None:
        record: dict[str, object] = {
            "cmd": "hook prompt",
            "delivered_ids": [2],
        }
        for name in REVIEW_FIELDS:
            record[name] = 1
        obs.log_call(self.home, record)
        log = self.home / "calls.jsonl"
        line = json.loads(log.read_text().splitlines()[-1])
        self.assertEqual(line["cmd"], "hook prompt")
        self.assertEqual(line["delivered_ids"], [2])
        for name in REVIEW_FIELDS:
            with self.subTest(name=name):
                self.assertNotIn(name, line)


class StartRatingsStayTests(RecallCase):
    """The start ratings stay: the sentence and the count in ``stats``."""

    def stats(self) -> dict[str, Any]:
        """Run ``muninn stats`` as a person does, and parse its answer."""
        out = io.StringIO()
        env = {
            key: value
            for key, value in (os.environ | self.env).items()
            if not key.startswith(("CLAUDE_CODE_SESSION", "CODEX_"))
        }
        with (
            mock.patch.dict(os.environ, env, clear=True),
            contextlib.redirect_stdout(out),
        ):
            code = cli.main(["stats"])
        report: dict[str, Any] = json.loads(out.getvalue())
        self.assertEqual(code, 0, report)
        return report

    def test_stats_still_counts_the_start_ratings(self) -> None:
        record: dict[str, object] = {
            "actor": f"codex:{S1[:12]}",
            "at": 1.0,
            "cmd": "hook session-start",
            "knowledge_ids": [A],
        }
        log = self.home / "calls.jsonl"
        log.write_text(json.dumps(record) + "\n")
        source = self.transcripts.add_source(
            S1, session=S1, provider="codex", cls="primary"
        )
        self.transcripts.add_event(
            source,
            self.repo,
            f"Memory {A}: useful — fits",
            kind="reply",
            role="assistant",
        )
        part = self.stats()["start_ratings"]
        counts = {"useful": 1, "noise": 0, "uncertain": 0, "unassessed": 0}
        self.assertEqual(part["sessions_read"], 1)
        self.assertEqual(part["by_provider"], {"codex": counts})
        self.assertEqual(part["by_memory"], {A: counts})

    def test_start_block_still_asks_for_a_rating(self) -> None:
        self.add(content="Use Python.")
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                text = self.body(self.start_hook(provider))
                self.assertIn(hook_frame.RATE_HINT, text.splitlines())
