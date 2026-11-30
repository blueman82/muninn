"""Session-start K_ ratings: the frame sentence and their review report."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from muninn import (
    cli,
    cli_hook,
    hook,
    hook_frame,
    hook_start,
    knowledge_push,
    recall_audit,
)
from tests.hook_support import AKIA, RecallCase

ASK = "Memory K_<id>: useful/noise/uncertain — reason"
OLD = "used or not"
OLD_HINT = "One line each, used or not: " + ASK
SHOWN = re.compile(r"^▓ \d+: (K_[0-9a-f]{32})$", re.M)
SID = "019a1b2c-3d4e-5f60-7182-93a4b5c6d7e8"
LIMITS = (("claude", hook.BLOCK_LIMIT), ("codex", hook.CODEX_BLOCK_LIMIT))
A = "K_" + "1" * 32
B = "K_" + "2" * 32
ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / ".codex" / "skills" / "muninn-recall-review" / "SKILL.md"


def flat(text: str) -> str:
    """Return the text in lower case with single spaces."""
    return " ".join(text.lower().split())


def start_line(tag: str, at: float, *ids: str) -> str:
    """Return the call-log line of one start block."""
    record = {"actor": f"codex:{tag}", "at": at, "knowledge_ids": list(ids)}
    return json.dumps(record | {"cmd": "hook session-start"})


class FrameTests(RecallCase):
    """The start block asks for ratings and keeps its byte limit."""

    def fill(self) -> None:
        """Add more long notes than one block can hold."""
        for n in range(14):
            self.add(content=f"Note {n}: " + "detail " * 40, created_at=20 + n)

    def assert_asks(self, text: str) -> None:
        """Check the sentence and both complete hints."""
        self.assertIn(ASK, text)
        self.assertIn(hook_frame.SEARCH_HINT, text)
        self.assertIn(hook_frame.OPEN_HINT, text)

    def test_sentence_asks_at_the_moment_of_use(self) -> None:
        hint = hook_frame.RATE_HINT
        self.assertIn(ASK, hint)
        self.assertIn("reply using it", hint)
        self.assertNotIn(OLD, hint.lower())
        self.assertEqual(hint.splitlines(), [hint])

    def test_sentence_is_not_longer_than_the_old_one(self) -> None:
        size = len(hook_frame.RATE_HINT.encode())
        self.assertLessEqual(size, len(OLD_HINT.encode()))

    def test_block_has_the_new_sentence_and_not_the_old(self) -> None:
        self.add(content="Use Python.")
        for provider, limit in LIMITS:
            with self.subTest(provider=provider):
                text = self.body(self.start_hook(provider))
                self.assertLessEqual(len(text.encode()), limit)
                self.assertIn(hook_frame.RATE_HINT, text.splitlines())
                self.assertNotIn(OLD, text.lower())

    def test_byte_limits_keep_their_values(self) -> None:
        self.assertEqual(hook.BLOCK_LIMIT, 4000)
        self.assertEqual(hook.CODEX_BLOCK_LIMIT, 2800)

    def test_reference_does_not_say_used_or_not(self) -> None:
        text = (ROOT / "docs" / "REFERENCE.md").read_text()
        self.assertNotIn(OLD, text.lower())

    def test_reference_explains_a_missing_rating_line(self) -> None:
        text = (ROOT / "docs" / "REFERENCE.md").read_text()
        start = text.index("### Reviewing automatic recall")
        section = text[start:].split("\n## ", 1)[0]
        self.assertIn("no rating line", section)
        self.assertIn("unassessed", section)
        self.assertIn(ASK, section)
        words = flat(section)
        self.assertIn("reply that uses it", words)
        self.assertIn("did not use", words)

    def test_skill_rates_in_the_reply_that_uses_an_item(self) -> None:
        words = flat(SKILL.read_text())
        self.assertNotIn("rates each", words)
        self.assertIn("reply that uses it", words)
        self.assertIn("usually means", words)
        self.assertIn("did not use", words)

    def test_block_asks_and_stays_in_each_provider_limit(self) -> None:
        self.fill()
        for provider, limit in LIMITS:
            with self.subTest(provider=provider):
                text = self.body(self.start_hook(provider))
                self.assertLessEqual(len(text.encode()), limit)
                self.assertTrue(SHOWN.findall(text))
                self.assert_asks(text)

    def test_block_asks_whenever_items_show_near_the_limits(self) -> None:
        self.fill()
        context = knowledge_push.knowledge_context(
            self.conn, self.scope, None, time.time()
        )
        for _, base in LIMITS:
            for limit in range(base - 300, base + 1, 10):
                with self.subTest(limit=limit):
                    text, shown = hook_start.render_block(
                        context, "repo", limit=limit
                    )
                    self.assertLessEqual(len(text.encode()), limit)
                    self.assertTrue(shown)
                    self.assert_asks(text)

    def test_only_a_block_with_items_asks(self) -> None:
        self.add(content="Use Python.")
        self.assertIn(ASK, self.body(self.start_hook()))
        text = self.body(self.start_hook(cwd="/some/where/else"))
        self.assertNotIn(ASK, text)

    def test_context_page_does_not_ask(self) -> None:
        self.add(content="Use Python.")
        context = knowledge_push.knowledge_context(
            self.conn, self.scope, None, time.time()
        )
        self.assertIn(ASK, hook_start.render_block(context, "repo")[0])
        self.assertNotIn(ASK, hook_start.render_page(context, "repo", 1))


class StartReviewTests(RecallCase):
    """recall-review joins start blocks to the replies of their session."""

    def setUp(self) -> None:
        super().setUp()
        for n, text in enumerate(("Use Python.", "Use tabs.", "Use make.")):
            self.add(content=text, created_at=20.0 + n)

    def start_block(
        self, session: str = SID, provider: str = "codex", **kw: object
    ) -> list[str]:
        """Run the installed start hook, which writes the call log.

        Args:
            session: Native session id of the payload.
            provider: Provider that runs the hook.
            **kw: Payload fields that override the defaults.

        Returns:
            The K_ ids that the block shows.
        """
        payload = self.payload(
            session_id=session,
            transcript_path=None,
            model="explicit-test-model",
            permission_mode="default",
            **kw,
        )
        raw = json.dumps(payload).encode()
        stdin = SimpleNamespace(buffer=io.BytesIO(raw))
        out = io.StringIO()
        with (
            mock.patch.object(sys, "stdin", stdin),
            contextlib.redirect_stdout(out),
        ):
            cli_hook.hook_main(
                ["session-start", "--provider", provider], self.env
            )
        shown = SHOWN.findall(self.body(json.loads(out.getvalue())))
        self.assertTrue(shown)
        return shown

    def add_thread(self, thread: str = SID, provider: str = "codex") -> int:
        """Add the indexed primary thread of a session."""
        return self.transcripts.add_source(
            thread, session=thread, provider=provider
        )

    def say(self, source: int, text: str, **kw: Any) -> int:
        """Add one event, an assistant reply unless told otherwise."""
        fields: dict[str, Any] = {"kind": "reply", "role": "assistant"}
        event = self.transcripts.add_event(
            source, self.repo, text, **(fields | kw)
        )
        assert event is not None
        return event

    def command(self, *args: str) -> dict[str, Any]:
        """Run a muninn command as a person does, and parse its answer."""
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
            code = cli.main(list(args))
        report: dict[str, Any] = json.loads(out.getvalue())
        self.assertEqual(code, 0, report)
        return report

    def review(self, *args: str) -> dict[str, Any]:
        """Run ``muninn recall-review`` and parse its answer."""
        return self.command("recall-review", *args)

    def ratings(self, entry: dict[str, Any]) -> dict[str, str]:
        """Map each item id of an entry to its rating."""
        items = entry["items"]
        found = {i["id"]: i["assessment"]["rating"] for i in items}
        self.assertEqual(len(found), len(items))
        return found

    def test_two_lines_give_two_ratings_and_one_unassessed(self) -> None:
        for provider in ("codex", "claude"):
            session = SID if provider == "codex" else "feedbeef-" + SID[9:]
            first, second, third = self.start_block(session, provider)
            source = self.add_thread(session, provider)
            one = self.say(source, f"Memory {first}: useful — named language")
            self.say(source, "next question", kind="prompt", role="user")
            self.say(source, f"Done.\nMemory {second}: Noise — not related")
            entry = next(
                e
                for e in self.review()["start_blocks"]
                if e["provider"] == provider
            )
            self.assertEqual(entry["session"], session[:12])
            self.assertEqual(entry["session_status"], "indexed")
            self.assertIsInstance(entry["at"], float)
            self.assertEqual(
                self.ratings(entry),
                {first: "useful", second: "noise", third: "unassessed"},
            )
            rated = {i["id"]: i["assessment"] for i in entry["items"]}
            self.assertEqual(rated[first]["ref"], self.ref(one))
            self.assertIn("named language", rated[first]["reason_preview"])
            self.assertEqual(rated[third], {"rating": "unassessed"})
        report = self.review()
        expected = {"useful": 1, "noise": 1, "uncertain": 0, "unassessed": 1}
        self.assertEqual(
            report["start_assessments"],
            {"claude": expected, "codex": expected},
        )
        self.assertEqual(report["deliveries"], [])
        self.assertFalse((self.home / recall_audit.NAME).exists())

    def test_only_a_real_reply_of_that_session_is_a_rating(self) -> None:
        first, second, third = self.start_block()
        source = self.add_thread()
        self.say(source, f"Memory {first}: useful/noise/uncertain — reason")
        self.say(
            source, f"Memory {second}: useful — x", kind="prompt", role="user"
        )
        self.say(source, f"Memory {second}: useful — quoted", flags=1)
        other = self.add_thread("77777777-" + SID[9:])
        self.say(other, f"Memory {third}: useful — other session")
        (entry,) = self.review()["start_blocks"]
        self.assertEqual(set(self.ratings(entry).values()), {"unassessed"})

    def test_subagent_replies_of_the_session_count(self) -> None:
        first, second, third = self.start_block()
        # The subagent is indexed first and shares the 12-character tag.
        sub = self.transcripts.add_source(
            SID[:12] + "-sub", session=SID, provider="codex", cls="subagent"
        )
        rated = self.say(sub, f"Memory {first}: useful — subagent")
        self.say(sub, f"Memory {second}: useful — subagent")
        self.say(self.add_thread(), f"Memory {second}: noise — main")
        (entry,) = self.review()["start_blocks"]
        self.assertEqual(entry["session_status"], "indexed")
        self.assertEqual(
            self.ratings(entry),
            {first: "useful", second: "noise", third: "unassessed"},
        )
        found = {i["id"]: i["assessment"] for i in entry["items"]}
        self.assertEqual(found[first]["ref"], self.ref(rated))

    def test_first_line_wins(self) -> None:
        first = self.start_block()[0]
        source = self.add_thread()
        self.say(source, f"Memory {first}: uncertain — not sure")
        self.say(source, f"Memory {first}: useful — later")
        (entry,) = self.review()["start_blocks"]
        self.assertEqual(self.ratings(entry)[first], "uncertain")

    def test_resumed_session_has_one_entry(self) -> None:
        shown = self.start_block()
        self.start_block(source="compact")
        self.add_thread()
        (entry,) = self.review()["start_blocks"]
        self.assertEqual(set(self.ratings(entry)), set(shown))
        self.assertEqual(
            self.review()["start_assessments"]["codex"]["unassessed"], 3
        )

    def test_log_keeps_every_id_of_a_large_block(self) -> None:
        for n in range(60):
            self.add(content=f"N{n}", created_at=40.0 + n)
        shown = self.start_block(provider="claude")
        self.assertGreater(len(shown), 25)
        log = (self.home / "calls.jsonl").read_bytes()
        for line in log.splitlines(keepends=True):
            self.assertLessEqual(len(line), 1024)
        source = self.add_thread(provider="claude")
        self.say(source, f"Memory {shown[-1]}: useful — last item")
        (entry,) = self.review()["start_blocks"]
        found = self.ratings(entry)
        self.assertEqual(set(found), set(shown))
        self.assertEqual(found[shown[-1]], "useful")
        counts = self.command("stats")["ai_commands"]
        self.assertEqual(counts["sessions_total"], 0)

    def test_ids_of_other_log_lines_are_ignored(self) -> None:
        other = [
            json.dumps(
                {"actor": actor, "at": 9.0, "cmd": cmd, "knowledge_ids": [B]}
            )
            for cmd in ("hook prompt", "search", "know")
            for actor in ("codex:aaaa", "codex:bbbb")
        ]
        lines = [start_line("aaaa", 1.0, A), *other]
        (self.home / "calls.jsonl").write_text("\n".join(lines) + "\n")
        (entry,) = self.review()["start_blocks"]
        self.assertEqual(entry["session"], "aaaa")
        self.assertEqual(entry["at"], 1.0)
        self.assertEqual(set(self.ratings(entry)), {A})

    def test_inherited_session_variable_keeps_the_block_session(self) -> None:
        self.env["CLAUDE_CODE_SESSION_ID"] = "outer-claude-session"
        first = self.start_block()[0]
        self.say(self.add_thread(), f"Memory {first}: useful — nested")
        (entry,) = self.review()["start_blocks"]
        self.assertEqual(entry["provider"], "codex")
        self.assertEqual(entry["session"], SID[:12])
        self.assertEqual(self.ratings(entry)[first], "useful")

    def test_review_prompt_covers_start_blocks(self) -> None:
        prompt = self.review()["review_prompt"]
        self.assertIn("start_blocks", prompt)
        self.assertIn("start_assessments", prompt)

    def test_lists_the_fifty_newest_sessions(self) -> None:
        lines = [start_line(f"s{n:04}", n + 1.0, A) for n in range(52)]
        (self.home / "calls.jsonl").write_text("\n".join(lines) + "\n")
        report = self.review()
        self.assertEqual(
            [e["session"] for e in report["start_blocks"]],
            [f"s{n:04}" for n in range(51, 1, -1)],
        )
        self.assertEqual(
            report["start_assessments"]["codex"]["unassessed"], 50
        )

    def test_batch_and_ack_keep_the_start_blocks(self) -> None:
        self.start_block()
        payload = {"muninn_provider": "codex", "prompt": "p"}
        for _ in range(recall_audit.BATCH):
            recall_audit.capture(self.home, payload, [], lambda n: n, {})
        before = self.review()["start_blocks"]
        self.assertEqual(len(before), 1)
        report = self.review("--batch", "1", "--ack")
        self.assertTrue(report["acknowledged"])
        self.assertEqual(report["start_blocks"], before)

    def test_reads_both_logs_and_skips_damaged_lines(self) -> None:
        old = [start_line("aaaa", 1.0, A), '{"actor": "codex:aaaa', "[1]"]
        new = ["5", start_line("aaaa", 2.0, A, B)]
        (self.home / "calls.jsonl.1").write_bytes(
            b"\xff\xfe\n" + ("\n".join(old) + "\n").encode()
        )
        (self.home / "calls.jsonl").write_text("\n".join(new) + "\n")
        (entry,) = self.review()["start_blocks"]
        self.assertEqual(entry["at"], 2.0)
        self.assertEqual(set(self.ratings(entry)), {A, B})
        (self.home / "calls.jsonl").write_text("")
        (entry,) = self.review()["start_blocks"]
        self.assertEqual(set(self.ratings(entry)), {A})

    def test_session_not_indexed_is_unresolved(self) -> None:
        self.start_block()
        (entry,) = self.review()["start_blocks"]
        self.assertEqual(entry["session_status"], "unresolved")
        self.assertEqual(set(self.ratings(entry).values()), {"unassessed"})

    def test_two_sessions_with_one_tag_are_unresolved(self) -> None:
        first = self.start_block()[0]
        self.say(self.add_thread(), f"Memory {first}: useful — a")
        self.add_thread(SID[:12] + "other-session")
        (entry,) = self.review()["start_blocks"]
        self.assertEqual(entry["session_status"], "unresolved")
        self.assertEqual(self.ratings(entry)[first], "unassessed")

    def test_reason_is_redacted_and_stays_out_of_the_log(self) -> None:
        first = self.start_block()[0]
        reply = f"Memory {first}: noise — zebracanary {AKIA}"
        self.say(self.add_thread(), reply)
        report = self.review()
        self.assertIn("zebracanary", json.dumps(report))
        self.assertNotIn(AKIA, json.dumps(report))
        log = (self.home / "calls.jsonl").read_text()
        self.assertNotIn("zebracanary", log)

    def test_no_start_block_gives_empty_fields(self) -> None:
        report = self.review()
        self.assertEqual(report["start_blocks"], [])
        self.assertEqual(report["start_assessments"], {})
