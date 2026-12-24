"""Regress native startup refresh and missed-boundary reporting composition."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
from typing import Any
from unittest import mock

from muninn import cli_hook, cursor_import, hook_learn, hook_pending
from tests.knowledge_context_support import KnowledgeContextCase
from tests.notes_support import do_notes
from tests.policy_patch import use_policy


class HookLearningLifecycleTests(KnowledgeContextCase):
    """Use real originals, knowledge producers and SQLite contention."""

    def setUp(self) -> None:
        super().setUp()
        self.policy = self.policy.model_copy(update={"context_bytes": 10000})
        use_policy(self, self.policy)
        self.env = dict(os.environ) | {
            "HOME": str(self.tmp / "native-home"),
            "MUNINN_HOME": str(self.home),
        }
        self.database = self.tmp / "cursor.vscdb"
        self.env["MUNINN_CURSOR_DB"] = str(self.database)
        with contextlib.closing(sqlite3.connect(self.database)) as conn, conn:
            conn.execute("CREATE TABLE cursorDiskKV(key TEXT,value TEXT)")
            conn.execute(
                "INSERT INTO cursorDiskKV VALUES(?,?)",
                (
                    "composerData:active",
                    '{"composerId":"active",'
                    '"fullConversationHeadersOnly":[]}',
                ),
            )

    def cursor_payload(self, event: str) -> dict[str, Any]:
        """Build the documented native event for one empty composer."""
        data = {
            "hook_event_name": event,
            "conversation_id": "active",
            "generation_id": "generation",
            "model": "explicit",
            "cursor_version": "snapshot",
            "workspace_roots": [self.scope.project_id],
        }
        if event == "sessionStart":
            data.update(session_id="active", is_background_agent=False)
        else:
            data.update(
                trigger="auto",
                context_usage_percent=85,
                context_tokens=120000,
                context_window_size=128000,
                message_count=1,
                messages_to_compact=1,
                is_first_compaction=True,
            )
        return data

    def dispatch(
        self, event: str, data: dict[str, Any], provider: str
    ) -> dict[str, Any]:
        """Run the real compact CLI with temporary provider and data homes."""
        output = io.StringIO()
        stream = io.TextIOWrapper(io.BytesIO(json.dumps(data).encode()))
        with (
            mock.patch.dict(os.environ, self.env, clear=True),
            mock.patch.object(cli_hook.sys, "stdin", stream),
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(
                cli_hook.hook_main([event, "--provider", provider], self.env),
                0,
            )
        raw = output.getvalue()
        self.assertEqual(len(raw.splitlines()), 1)
        return json.loads(raw)

    def logs(self) -> list[dict[str, Any]]:
        """Read only the isolated call log's content-free observations."""
        return [
            json.loads(line)
            for line in (self.home / "calls.jsonl").read_text().splitlines()
        ]

    def test_empty_cursor_start_refreshes_permitted_context_without_capture(
        self,
    ) -> None:
        ident = self.add()
        counts = cursor_import.run(
            self.home,
            self.database,
            str(self.scope.project_id),
            0,
            conversation_id="active",
        )
        self.assertEqual(counts["conversations_seen"], 0)
        with mock.patch.object(hook_learn, "capture_boundary") as captured:
            answer = self.dispatch(
                "session-start", self.cursor_payload("sessionStart"), "cursor"
            )
            captured.assert_not_called()
        self.assertEqual(set(answer), {"additional_context"})
        self.assertIn(ident, answer["additional_context"])
        self.assertIn("Use Python.", answer["additional_context"])
        self.assertNotIn("cursor_import_failed", json.dumps(self.logs()))
        self.assertFalse(any(row.get("accepted") for row in self.logs()))
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM source WHERE provider='cursor'"
            ).fetchone()[0],
            0,
        )

    def test_a_locked_store_does_not_stop_the_hook(self) -> None:
        data = {
            "hook_event_name": "SessionEnd",
            "session_id": "native",
            "cwd": str(self.tmp),
            "transcript_path": str(self.path),
            "reason": "other",
        }
        self.conn.execute("BEGIN EXCLUSIVE")
        try:
            self.assertEqual(self.dispatch("session-end", data, "codex"), {})
        finally:
            self.conn.rollback()
        (note,) = (self.home / hook_pending.FOLDER).iterdir()
        self.assertIn("native", note.read_text())
        self.assertNotIn("error", self.logs()[-1])

    def test_only_an_empty_compaction_is_tried_again(self) -> None:
        end = self.cursor_payload("sessionEnd") | {
            "session_id": "active",
            "reason": "completed",
            "duration_ms": 1,
            "is_background_agent": False,
            "final_status": "done",
        }
        with mock.patch.object(hook_learn, "capture_boundary") as captured:
            self.dispatch(
                "pre-compact", self.cursor_payload("preCompact"), "cursor"
            )
            self.dispatch("session-end", end, "cursor")
            do_notes(self.home, self.env)
            captured.assert_not_called()
        # A chat that compacts has messages, so only its note stays.
        (note,) = (self.home / hook_pending.FOLDER).iterdir()
        self.assertIn("preCompact", note.read_text())
        hook, _, capture = self.logs()
        self.assertEqual(hook["counts"]["conversations_seen"], 0)
        self.assertEqual(hook["error"], "cursor_import_empty")
        self.assertEqual(
            (capture["accepted"], capture["error_code"]),
            (False, "source_unavailable"),
        )
        self.assertNotIn("recovery_gaps", capture)
