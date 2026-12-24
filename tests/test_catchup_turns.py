"""Catch-up gives each session a turn at the right time, and only then."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing
from unittest import mock

from muninn import hook_learn, review_catchup, review_db, store
from muninn.review_catchup import CatchUp
from tests.classify_claude_support import MAIN, SESSION, claude_rec
from tests.ingest_support import SEG, line, rollout
from tests.policy_patch import use_policy
from tests.test_classify import codex_meta, user_msg
from tests.test_review_requests import RequestCase

HOUR = 3600.0


class CatchUpTurnTests(RequestCase):
    """Use the store, the lock and the quiet time of the poller."""

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(mock.patch.object(review_catchup, "QUIET_S", HOUR))
        # One part for all lines.
        self.policy = self.policy.model_copy(update={"max_input_bytes": 65536})
        use_policy(self, self.policy)
        self.later = time.time() + 2 * HOUR
        self.state = CatchUp(since=0.0)

    def turn(self, after: float = 0.0) -> None:
        """Give one source a turn some seconds after the quiet time."""
        self.state.after_id, self.state.due = 0, 0.0
        review_catchup.catch_up_due(
            self.home, self.policy, self.later + after, self.state
        )

    def rewrite(self) -> None:
        """Write the changed records and index them."""
        self.path.write_bytes(b"".join(map(line, self.records)))
        self.bump(self.path)
        self.run_ingest()

    def windows(self) -> list[tuple[int, int]]:
        """Return the first and last line of each request."""
        return [
            tuple(row)
            for row in self.conn.execute(
                "SELECT from_line,through_line FROM review_request "
                "ORDER BY from_line"
            )
        ]

    def cursors(self) -> list[tuple[int, ...]]:
        """Return the four cursors of each known source."""
        return [
            tuple(row)
            for row in self.conn.execute(
                "SELECT activation_line,examined_line,eligible_line,"
                "completed_line FROM review_source"
            )
        ]

    def test_a_first_line_with_no_time_does_not_hide_a_session(self) -> None:
        repo = str(self.tmp)
        first = {"type": "session-owner", "sessionId": SESSION}
        prompt = claude_rec("user", "use tabs", cwd=repo)
        self.write(MAIN, [first, prompt], root="claude-projects")
        self.run_ingest()
        self.conn.execute(
            "UPDATE source SET status='missing' WHERE provider='codex'"
        )
        self.turn()
        self.assertEqual(self.windows(), [(1, 2)])

    def test_a_session_from_before_learning_counts_as_history(self) -> None:
        self.records[2]["timestamp"] = "2026-01-04T00:00:00Z"
        self.rewrite()
        self.conn.execute("UPDATE source SET first_seen=1800000001.0")
        self.later = 1800000001.0 + 2 * HOUR
        for start in ("unixepoch('2026-01-03')", "10.0"):
            self.conn.execute(
                f"UPDATE review_control SET activated_at={start}"
            )
            # The second time, the new line belongs to a known session.
            self.turn()
            self.assertEqual(self.cursors(), [(3, 3, 3, 3)])
            self.assertEqual(self.windows(), [])
        self.append(self.path, [user_msg(4, "a new line")])
        self.run_ingest()
        self.turn()
        self.assertEqual(self.windows(), [(4, 4)])

    def test_a_session_with_no_time_at_all_counts_as_history(self) -> None:
        for record in self.records:
            del record["timestamp"]
        self.rewrite()
        self.turn()
        self.assertEqual(self.cursors(), [(3, 3, 3, 3)])
        self.assertEqual(self.windows(), [])

    def test_a_refused_session_waits_for_new_lines_or_an_hour(self) -> None:
        refuse = mock.Mock(side_effect=ValueError("source_unavailable"))
        with mock.patch.object(review_catchup, "_native", refuse):
            for after, calls in ((0.0, 1), (60.0, 1), (HOUR, 2)):
                self.turn(after)
                self.assertEqual(refuse.call_count, calls)
            self.append(self.path, [user_msg(4, "a new line")])
            self.run_ingest()
            self.turn(HOUR + 60)
            self.assertEqual(refuse.call_count, 3)
        self.assertEqual(self.cursors(), [])

    def test_a_wrong_folder_does_not_drop_a_session(self) -> None:
        roots = json.dumps({"codex-sessions": str(self.home)})
        with mock.patch.dict(os.environ, {"MUNINN_ROOTS": roots}):
            self.turn()
        self.assertEqual((self.cursors(), self.windows()), ([], []))
        self.turn(HOUR)
        self.assertEqual(self.windows(), [(1, 3)])

    def test_a_running_session_stays_with_its_hooks(self) -> None:
        self.turn(-1.5 * HOUR)
        self.assertEqual(self.windows(), [])
        self.turn()
        self.assertEqual(self.windows(), [(1, 3)])

    def test_the_stored_sessions_stay_with_their_hooks(self) -> None:
        self.state = review_catchup.begin(self.home, time.time())
        self.write(
            rollout(SEG),
            [codex_meta("user", SEG), user_msg(1, "stored later")],
        )
        self.run_ingest()
        self.turn()
        self.turn()
        self.assertEqual(self.windows(), [(1, 2)])
        # A hook of the older session finds all of its lines.
        payload = {
            "hook_event_name": "SessionEnd",
            "session_id": self.records[0]["payload"].get("session_id"),
            "transcript_path": str(self.path),
            "cwd": str(self.tmp),
            "reason": "other",
        }
        found = hook_learn.capture_boundary(
            self.home,
            "codex",
            "session-end",
            json.dumps(payload).encode(),
            self.policy,
        )
        self.assertEqual(found.code, "persisted")
        self.assertIn((1, 3), self.windows())

    def test_a_restart_keeps_the_start_time(self) -> None:
        self.assertEqual(review_catchup.begin(self.home, 5.0).since, 5.0)
        self.assertEqual(review_catchup.begin(self.home, 9.0).since, 5.0)

    def test_a_turn_that_did_not_commit_comes_again(self) -> None:
        with (
            closing(store.connect_ro(store.db_path(self.home))) as reader,
            mock.patch.object(review_db, "COMMIT_WAIT_MS", 50),
        ):
            reader.execute("BEGIN")
            reader.execute("SELECT count(*) FROM source").fetchone()
            with self.assertRaises(sqlite3.OperationalError):
                self.turn()
        self.turn()
        self.assertEqual(self.windows(), [(1, 3)])

    def logs(self) -> list[dict[str, object]]:
        """Read the log records without their time."""
        text = (self.home / "calls.jsonl").read_text()
        rows = [json.loads(row) for row in text.splitlines()]
        return [{k: v for k, v in r.items() if k != "at"} for r in rows]

    def test_a_new_start_time_logs_the_sessions_that_it_leaves(self) -> None:
        review_catchup.begin(self.home, time.time())
        review_catchup.begin(self.home, time.time())
        started = {"event": "review_catchup_started", "sessions_left": 1}
        self.assertEqual(self.logs(), [started])
        (self.home / "status.json").unlink()
        review_catchup.begin(self.home, 1.0)
        self.assertEqual(
            self.logs(), [started, started | {"sessions_left": 0}]
        )

    def test_a_refused_session_is_logged_one_time(self) -> None:
        with mock.patch.object(
            review_catchup,
            "_native",
            side_effect=ValueError("source_unavailable"),
        ):
            self.turn()
            self.turn(2 * HOUR)
        self.assertEqual(self.logs(), [{"event": "review_catchup_refused"}])

    def test_a_session_that_catch_up_knows_is_not_left(self) -> None:
        self.turn()
        self.records.append(user_msg(3, "use tabs"))
        self.rewrite()
        review_catchup.begin(self.home, time.time())
        started = [r for r in self.logs() if "sessions_left" in r]
        self.assertEqual([r["sessions_left"] for r in started], [0])
