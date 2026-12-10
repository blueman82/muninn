"""The heartbeat writes live start-rating counts into ``status.json``."""

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from typing import Any

from muninn import cli_maint, ingest, obs, store
from tests.hook_support import AKIA, RecallCase

A = "K_" + "1" * 32
B = "K_" + "2" * 32
S1 = "11111111-aaaa-7000-8000-000000000001"
S2 = "22222222-bbbb-7000-8000-000000000002"
KEYS = {"at", "by_provider", "unresolved_by_provider"}


def counts(**found: int) -> dict[str, int]:
    """Return the four counts, with zero for each count not given."""
    names = ("useful", "noise", "uncertain", "unassessed")
    return dict.fromkeys(names, 0) | found


def start_line(
    session: str, at: float, *ids: str, provider: str = "codex"
) -> str:
    """Return the call-log line of one start block."""
    record: dict[str, object] = {
        "actor": f"{provider}:{session[:12]}",
        "at": at,
        "cmd": "hook session-start",
        "knowledge_ids": list(ids),
    }
    return json.dumps(record)


class LiveRatingTests(RecallCase):
    """The value ``start_ratings`` of the heartbeat."""

    def log(self, *lines: str) -> None:
        """Write the current call log."""
        text = "\n".join(lines) + "\n"
        (self.home / "calls.jsonl").write_text(text)

    def thread(self, session: str = S1, provider: str = "codex") -> int:
        """Add one indexed primary thread and return its source."""
        return self.transcripts.add_source(
            session, session=session, provider=provider, cls="primary"
        )

    def say(self, source: int, text: str) -> None:
        """Add one assistant reply."""
        self.transcripts.add_event(
            source, self.repo, text, kind="reply", role="assistant"
        )

    def beat(self) -> dict[str, Any]:
        """Write a heartbeat as after a pass, and read ``status.json``."""
        cli_maint.heartbeat(self.home, ingest.PassStats(), self.env)
        found: dict[str, Any] = json.loads(
            (self.home / "status.json").read_text()
        )
        return found

    def test_heartbeat_writes_the_rating_counts(self) -> None:
        self.log(
            start_line(S1, 1.0, A, B),
            start_line(S2, 2.0, A, provider="claude"),
        )
        self.say(self.thread(), f"Memory {A}: useful — fits")
        before = time.time()
        part = self.beat()["start_ratings"]
        self.assertEqual(set(part), KEYS)
        self.assertGreaterEqual(part["at"], before - 1)
        self.assertLessEqual(part["at"], time.time() + 1)
        want = {"codex": counts(useful=1, unassessed=1)}
        self.assertEqual(part["by_provider"], want)
        self.assertEqual(part["unresolved_by_provider"], {"claude": 1})

    def test_a_fresh_value_stays(self) -> None:
        self.log(start_line(S1, 1.0, A))
        source = self.thread()
        self.say(source, f"Memory {A}: useful — fits")
        first = self.beat()["start_ratings"]
        want = {"codex": counts(useful=1)}
        self.assertEqual(first["by_provider"], want)
        self.say(source, f"Memory {A}: noise — no fit")
        self.assertEqual(self.beat()["start_ratings"], first)

    def test_count_runs_while_the_writer_lock_is_held(self) -> None:
        self.log(start_line(S1, 1.0, A))
        self.say(self.thread(), f"Memory {A}: useful — fits")
        with store.writer_lock(self.home, wait_s=0):
            part = self.beat()["start_ratings"]
        want = {"codex": counts(useful=1)}
        self.assertEqual(part["by_provider"], want)

    def test_a_value_of_five_minutes_is_counted_again(self) -> None:
        self.log(start_line(S1, 1.0, A))
        self.say(self.thread(), f"Memory {A}: useful — fits")
        stamp = time.time() - 301
        old = {"at": stamp, "by_provider": {}, "unresolved_by_provider": {}}
        obs.write_status(self.home, {"start_ratings": old})
        part = self.beat()["start_ratings"]
        self.assertEqual(part["by_provider"], {"codex": counts(useful=1)})
        self.assertGreater(part["at"], stamp)

    def test_heartbeat_keeps_its_other_fields(self) -> None:
        self.log(start_line(S1, 1.0, A))
        status = self.beat()
        for key in ("last_pass_at", "schema_version", "start_ratings"):
            with self.subTest(key=key):
                self.assertIn(key, status)

    def test_value_holds_no_text_and_no_session(self) -> None:
        self.log(start_line(S1, 1.0, A))
        reply = f"zebraprefix\nMemory {A}: noise — zebracanary {AKIA}"
        self.say(self.thread(), reply)
        part = self.beat()["start_ratings"]
        self.assertEqual(part["by_provider"], {"codex": counts(noise=1)})
        text = json.dumps(part)
        for word in ("zebraprefix", "zebracanary", AKIA, S1[:12], A):
            with self.subTest(word=word):
                self.assertNotIn(word, text)

    def test_missing_store_gives_no_value_and_no_error(self) -> None:
        with tempfile.TemporaryDirectory() as text:
            home = Path(text)
            log = home / "calls.jsonl"
            log.write_text(start_line(S1, 1.0, A) + "\n")
            env = {"MUNINN_HOME": text}
            cli_maint.heartbeat(home, ingest.PassStats(), env)
            status = json.loads((home / "status.json").read_text())
        self.assertIn("last_pass_at", status)
        self.assertNotIn("start_ratings", status)
        self.log(start_line(S1, 1.0, A))
        self.assertIn("start_ratings", self.beat())
