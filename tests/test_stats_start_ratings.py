"""``muninn stats`` counts the ratings of start-block items."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest import mock

from muninn import cli
from tests.hook_support import AKIA, RecallCase

ROOT = Path(__file__).resolve().parent.parent
A = "K_" + "1" * 32
B = "K_" + "2" * 32
C = "K_" + "3" * 32
S1 = "11111111-aaaa-7000-8000-000000000001"
S2 = "22222222-bbbb-7000-8000-000000000002"
RATINGS = ("useful", "noise", "uncertain", "unassessed")
KEYS = {
    "sessions_limit",
    "sessions_read",
    "sessions_unresolved",
    "by_provider",
    "by_memory",
    "unresolved_by_provider",
}
OLD_PLACES = ("muninn.cli_recall_review", "muninn.recall_audit")
# A fresh process builds the stats report, then names the loaded modules.
ALONE = """
import json, os, sys
from pathlib import Path
from muninn import store
from muninn.obs_stats import stats

home = Path(sys.argv[1])
conn = store.connect_ro(store.db_path(home))
part = stats(conn, home, dict(os.environ))["start_ratings"]
loaded = [name for name in sys.argv[2:] if name in sys.modules]
print(json.dumps({"part": part, "loaded": loaded}))
"""


def counts(**found: int) -> dict[str, int]:
    """Return the four counts, with zero for each count not given."""
    return dict.fromkeys(RATINGS, 0) | found


def start_line(
    session: str, at: float, *ids: object, provider: str = "codex"
) -> str:
    """Return the call-log line of one start block."""
    record: dict[str, object] = {
        "actor": f"{provider}:{session[:12]}",
        "at": at,
        "cmd": "hook session-start",
        "knowledge_ids": list(ids),
    }
    return json.dumps(record)


class StartRatingStatsTests(RecallCase):
    """The ``start_ratings`` part of ``stats``, from logs and replies."""

    def log(self, *lines: str) -> None:
        """Write the current call log."""
        text = "\n".join(lines) + "\n"
        (self.home / "calls.jsonl").write_text(text)

    def thread(
        self,
        session: str = S1,
        provider: str = "codex",
        cls: str = "primary",
        thread: str | None = None,
    ) -> int:
        """Add one indexed thread of a session and return its source."""
        return self.transcripts.add_source(
            thread or session, session=session, provider=provider, cls=cls
        )

    def say(self, source: int, text: str, **kw: Any) -> None:
        """Add one event, an assistant reply unless told otherwise."""
        fields: dict[str, Any] = {"kind": "reply", "role": "assistant"}
        self.transcripts.add_event(source, self.repo, text, **(fields | kw))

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
        """Run ``stats`` and return its ``start_ratings`` part."""
        found: dict[str, Any] = self.command("stats")["start_ratings"]
        self.assertEqual(set(found), KEYS)
        return found

    def test_one_line_gives_useful_and_unassessed(self) -> None:
        self.log(start_line(S1, 1.0, A, B))
        self.say(self.thread(), f"Memory {A}: useful — named the language")
        self.assertEqual(
            self.ratings(),
            {
                "sessions_limit": 50,
                "sessions_read": 1,
                "sessions_unresolved": 0,
                "by_provider": {"codex": counts(useful=1, unassessed=1)},
                "by_memory": {
                    A: counts(useful=1),
                    B: counts(unassessed=1),
                },
                "unresolved_by_provider": {},
            },
        )

    def test_noise_and_uncertain_count_under_their_names(self) -> None:
        self.log(start_line(S2, 1.0, A, B, C, provider="claude"))
        source = self.thread(S2, "claude")
        self.say(source, f"Done.\nMemory {A}: Noise — not related")
        self.say(source, "next question", kind="prompt", role="user")
        self.say(source, f"Memory {B}: uncertain — not sure")
        found = self.ratings()
        self.assertEqual(
            found["by_provider"],
            {"claude": counts(noise=1, uncertain=1, unassessed=1)},
        )
        self.assertEqual(
            found["by_memory"],
            {
                A: counts(noise=1),
                B: counts(uncertain=1),
                C: counts(unassessed=1),
            },
        )

    def test_each_provider_and_each_memory_has_its_counts(self) -> None:
        self.log(
            start_line(S1, 1.0, A, B),
            start_line(S2, 2.0, A, provider="claude"),
        )
        self.say(self.thread(), f"Memory {A}: useful — fits")
        self.say(self.thread(S2, "claude"), f"Memory {A}: noise — no")
        found = self.ratings()
        self.assertEqual(found["sessions_read"], 2)
        self.assertEqual(found["sessions_unresolved"], 0)
        self.assertEqual(
            found["by_provider"],
            {
                "codex": counts(useful=1, unassessed=1),
                "claude": counts(noise=1),
            },
        )
        self.assertEqual(
            found["by_memory"],
            {A: counts(useful=1, noise=1), B: counts(unassessed=1)},
        )

    def test_session_not_indexed_counts_as_unresolved(self) -> None:
        self.log(start_line(S1, 1.0, A))
        # A different session has the line, and it got no start block.
        self.say(self.thread(S2), f"Memory {A}: useful — other session")
        found = self.ratings()
        self.assertEqual(found["sessions_read"], 1)
        self.assertEqual(found["sessions_unresolved"], 1)
        self.assertEqual(found["by_memory"], {})
        self.assertEqual(found["by_provider"], {})
        self.assertEqual(found["unresolved_by_provider"], {"codex": 1})

    def test_two_sessions_with_one_tag_count_as_unresolved(self) -> None:
        self.log(start_line(S1, 1.0, A))
        self.say(self.thread(), f"Memory {A}: useful — a")
        self.thread(S1[:12] + "other-session")
        found = self.ratings()
        self.assertEqual(found["sessions_unresolved"], 1)
        self.assertEqual(found["by_memory"], {})
        self.assertEqual(found["unresolved_by_provider"], {"codex": 1})

    def test_unresolved_items_stay_out_of_the_rating_counts(self) -> None:
        self.log(
            start_line(S1, 1.0, A, B),
            start_line(S2, 2.0, A, B, C, provider="claude"),
            start_line("lost-session", 3.0, C, provider="claude"),
        )
        self.say(self.thread(), f"Memory {A}: useful — fits")
        self.say(self.thread(S2, "claude"), f"Memory {B}: noise — no")
        found = self.ratings()
        self.assertEqual(found["sessions_read"], 3)
        self.assertEqual(found["sessions_unresolved"], 1)
        self.assertEqual(
            found["by_provider"],
            {
                "codex": counts(useful=1, unassessed=1),
                "claude": counts(noise=1, unassessed=2),
            },
        )
        self.assertEqual(
            found["by_memory"],
            {
                A: counts(useful=1, unassessed=1),
                B: counts(noise=1, unassessed=1),
                C: counts(unassessed=1),
            },
        )
        self.assertEqual(found["unresolved_by_provider"], {"claude": 1})

    def test_primary_reply_comes_before_a_subagent_reply(self) -> None:
        self.log(start_line(S1, 1.0, A, B, C))
        # The subagent is indexed first and shares the 12-character tag.
        sub = self.thread(cls="subagent", thread=S1[:12] + "-sub")
        self.say(sub, f"Memory {A}: useful — subagent")
        self.say(sub, f"Memory {B}: useful — subagent")
        self.say(self.thread(), f"Memory {A}: noise — main")
        found = self.ratings()
        self.assertEqual(found["sessions_unresolved"], 0)
        self.assertEqual(
            found["by_memory"],
            {
                A: counts(noise=1),
                B: counts(useful=1),
                C: counts(unassessed=1),
            },
        )

    def test_only_a_real_assistant_reply_is_a_rating(self) -> None:
        self.log(start_line(S1, 1.0, A, B, C))
        source = self.thread()
        self.say(source, f"Memory {A}: useful/noise/uncertain — reason")
        self.say(
            source, f"Memory {A}: useful — typed", kind="prompt", role="user"
        )
        self.say(source, f"Memory {B}: useful — quoted", flags=1)
        self.say(source, f"Memory {C}: uncertain — first")
        self.say(source, f"Memory {C}: useful — later")
        self.assertEqual(
            self.ratings()["by_memory"],
            {
                A: counts(unassessed=1),
                B: counts(unassessed=1),
                C: counts(uncertain=1),
            },
        )

    def test_reads_the_fifty_newest_sessions(self) -> None:
        # The two oldest sessions have a different item.
        lines = [
            start_line(f"s{n:04}", n + 1.0, B if n < 2 else A)
            for n in range(52)
        ]
        self.log(*lines)
        self.assertEqual(
            self.ratings(),
            {
                "sessions_limit": 50,
                "sessions_read": 50,
                "sessions_unresolved": 50,
                "by_provider": {},
                "by_memory": {},
                "unresolved_by_provider": {"codex": 50},
            },
        )

    def test_resumed_session_counts_each_item_one_time(self) -> None:
        self.log(start_line(S1, 1.0, A), start_line(S1, 2.0, A, B))
        self.say(self.thread(), f"Memory {A}: useful — again")
        found = self.ratings()
        self.assertEqual(found["sessions_read"], 1)
        self.assertEqual(
            found["by_memory"],
            {A: counts(useful=1), B: counts(unassessed=1)},
        )

    def test_other_and_damaged_log_lines_give_nothing(self) -> None:
        other = [
            json.dumps(
                {
                    "actor": "codex:" + S1[:12],
                    "at": 9.0,
                    "cmd": cmd,
                    "knowledge_ids": [B],
                }
            )
            for cmd in ("hook prompt", "search", "know")
        ]
        person = json.dumps(
            {
                "actor": "user",
                "at": 3.0,
                "cmd": "hook session-start",
                "knowledge_ids": [C],
            }
        )
        self.log(
            start_line(S1, 1.0, A, "K_short", 7),
            *other,
            person,
            '{"actor": "codex:' + S1[:12],
            "[1]",
        )
        self.thread()
        found = self.ratings()
        self.assertEqual(found["sessions_read"], 1)
        self.assertEqual(found["by_memory"], {A: counts(unassessed=1)})

    def test_no_start_block_gives_zero_counts(self) -> None:
        self.assertEqual(
            self.ratings(),
            {
                "sessions_limit": 50,
                "sessions_read": 0,
                "sessions_unresolved": 0,
                "by_provider": {},
                "by_memory": {},
                "unresolved_by_provider": {},
            },
        )

    def test_output_has_no_reply_text_and_no_reason_text(self) -> None:
        self.log(start_line(S1, 1.0, A))
        reply = f"zebraprefix words\nMemory {A}: noise — zebracanary {AKIA}"
        self.say(self.thread(), reply)
        report = self.command("stats")
        part = report["start_ratings"]
        self.assertEqual(part["by_memory"], {A: counts(noise=1)})
        text = json.dumps(report)
        for word in ("zebraprefix", "zebracanary", AKIA, "reason_preview"):
            self.assertNotIn(word, text)
        # The part names no session and no place in a transcript.
        self.assertNotIn(S1[:12], json.dumps(part))

    def test_usage_flag_keeps_the_part(self) -> None:
        self.log(start_line(S1, 1.0, A))
        self.thread()
        report = self.command("stats", "--usage")
        self.assertIn("usage_totals", report)
        part = report["start_ratings"]
        self.assertEqual(set(part), KEYS)
        self.assertEqual(part["by_memory"], {A: counts(unassessed=1)})

    def test_reads_the_older_call_log_too(self) -> None:
        old = start_line(S1, 1.0, A) + "\n"
        (self.home / "calls.jsonl.1").write_text(old)
        self.log(start_line(S2, 2.0, B, provider="claude"))
        self.say(self.thread(), f"Memory {A}: useful — old log")
        self.thread(S2, "claude")
        found = self.ratings()
        self.assertEqual(found["sessions_read"], 2)
        self.assertEqual(
            found["by_memory"],
            {A: counts(useful=1), B: counts(unassessed=1)},
        )

    def test_stats_counts_without_the_recall_review_code(self) -> None:
        self.log(start_line(S1, 1.0, A, B))
        self.say(self.thread(), f"Memory {A}: useful — fits")
        done = subprocess.run(
            [sys.executable, "-c", ALONE, str(self.home), *OLD_PLACES],
            capture_output=True,
            cwd=ROOT,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        answer = json.loads(done.stdout)
        self.assertEqual(
            answer["part"]["by_memory"],
            {A: counts(useful=1), B: counts(unassessed=1)},
        )
        # The count ran, and it loaded no recall-review module.
        self.assertEqual(answer["loaded"], [])
