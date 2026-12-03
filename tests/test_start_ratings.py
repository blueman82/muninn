"""Session-start K_ ratings: the frame sentence and their count."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import time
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
)
from tests.hook_support import RecallCase

ASK = "Memory K_<id>: useful/noise/uncertain — reason"
OLD = "used or not"
OLD_HINT = "One line each, used or not: " + ASK
SHOWN = re.compile(r"^▓ \d+: (K_[0-9a-f]{32})$", re.M)
SID = "019a1b2c-3d4e-5f60-7182-93a4b5c6d7e8"
LIMITS = (("claude", hook.BLOCK_LIMIT), ("codex", hook.CODEX_BLOCK_LIMIT))


def counts(**found: int) -> dict[str, int]:
    """Return the four counts, with zero for each count not given."""
    names = ("useful", "noise", "uncertain", "unassessed")
    return dict.fromkeys(names, 0) | found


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


class StartHookRatingTests(RecallCase):
    """``stats`` joins real start blocks to the replies of their session."""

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

    def ratings(self) -> dict[str, Any]:
        """Run ``muninn stats`` and return its ``start_ratings`` part."""
        found: dict[str, Any] = self.command("stats")["start_ratings"]
        return found

    def test_two_lines_give_two_ratings_and_one_unassessed(self) -> None:
        shown: list[str] = []
        for provider in ("codex", "claude"):
            session = SID if provider == "codex" else "feedbeef-" + SID[9:]
            shown = self.start_block(session, provider)
            source = self.add_thread(session, provider)
            self.say(source, f"Memory {shown[0]}: useful — named language")
            self.say(source, "next question", kind="prompt", role="user")
            self.say(source, f"Done.\nMemory {shown[1]}: Noise — not related")
        found = self.ratings()
        expected = counts(useful=1, noise=1, unassessed=1)
        self.assertEqual(
            found["by_provider"], {"claude": expected, "codex": expected}
        )
        self.assertEqual(
            found["by_memory"],
            {
                shown[0]: counts(useful=2),
                shown[1]: counts(noise=2),
                shown[2]: counts(unassessed=2),
            },
        )

    def test_first_line_wins(self) -> None:
        first = self.start_block()[0]
        source = self.add_thread()
        self.say(source, f"Memory {first}: uncertain — not sure")
        self.say(source, f"Memory {first}: useful — later")
        found = self.ratings()["by_memory"][first]
        self.assertEqual((found["uncertain"], found["useful"]), (1, 0))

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
        report = self.command("stats")
        found = report["start_ratings"]["by_memory"]
        self.assertEqual(set(found), set(shown))
        self.assertEqual(found[shown[-1]]["useful"], 1)
        self.assertEqual(report["ai_commands"]["sessions_total"], 0)

    def test_inherited_session_variable_keeps_the_block_session(self) -> None:
        self.env["CLAUDE_CODE_SESSION_ID"] = "outer-claude-session"
        first = self.start_block()[0]
        self.say(self.add_thread(), f"Memory {first}: useful — nested")
        found = self.ratings()
        self.assertEqual(set(found["by_provider"]), {"codex"})
        self.assertEqual(found["by_memory"][first]["useful"], 1)
