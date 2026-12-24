"""Run the hooks, and do the captures that they noted, as the poller does."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import time
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest import mock

from muninn import (
    cli_hook,
    cli_serve,
    cursor_import,
    hook_pending,
    store,
)
from tests.ingest_support import TID, line, rollout
from tests.test_classify import codex_meta
from tests.test_review_requests import RequestCase

NEW = "00000000-aaaa-bbbb-cccc-000000000009"


def do_notes(home: Path, env: Mapping[str, str]) -> None:
    """Take each note, as after a good pass that began just now."""
    notes = hook_pending.Notes(home, env, lambda: None)
    notes.began = time.time() + 1
    with mock.patch.dict(os.environ, env, clear=True):
        notes.tick()


class NotesCase(RequestCase):
    """The real hook command and the real poller step."""

    def setUp(self) -> None:
        super().setUp()
        self.records[0]["payload"]["session_id"] = TID
        self.path.write_bytes(b"".join(map(line, self.records)))
        self.bump(self.path)
        self.run_ingest()
        self.env = dict(os.environ) | {
            "HOME": str(self.tmp / "native-home"),
            "MUNINN_HOME": str(self.home),
        }
        self.folder = self.home / hook_pending.FOLDER

    def payload(self, event: str = "SessionEnd") -> dict[str, Any]:
        """Build a native Codex payload with a field that nobody knows."""
        return {
            "session_id": TID,
            "cwd": str(self.tmp),
            "transcript_path": str(self.path),
            "hook_event_name": event,
            "reason": "other",
            "trigger": "auto",
            "turn_id": "turn",
            "model": "explicit",
            "custom_instructions": "zebra text",
            "last_message": "zebra text",
        }

    def cursor_payload(self) -> dict[str, Any]:
        """Build a Cursor conversation and the payload of its compaction."""
        database = self.tmp / "cursor.vscdb"
        self.env["MUNINN_CURSOR_DB"] = str(database)
        with closing(sqlite3.connect(database)) as conn, conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS cursorDiskKV(key TEXT,value TEXT)"
            )
        self.chat(1)
        return {
            "hook_event_name": "preCompact",
            "conversation_id": "active",
            "generation_id": "generation",
            "model": "explicit",
            "cursor_version": "snapshot",
            "workspace_roots": [str(self.tmp)],
            "trigger": "auto",
            "context_usage_percent": 85,
            "context_tokens": 120000,
            "context_window_size": 128000,
            "message_count": 1,
            "messages_to_compact": 1,
            "is_first_compaction": True,
        }

    def chat(self, count: int) -> None:
        """Give the Cursor conversation this number of messages."""
        heads = [{"bubbleId": str(n)} for n in range(count)]
        composer = {
            "composerId": "active",
            "fullConversationHeadersOnly": heads,
        }
        rows = [("composerData:active", json.dumps(composer))] + [
            (f"bubbleId:active:{n}", json.dumps({"type": 1, "text": f"q{n}"}))
            for n in range(count)
        ]
        with closing(sqlite3.connect(self.tmp / "cursor.vscdb")) as conn, conn:
            conn.execute("DELETE FROM cursorDiskKV")
            conn.executemany("INSERT INTO cursorDiskKV VALUES(?,?)", rows)

    def hook(
        self,
        event: str = "session-end",
        payload: dict[str, Any] | None = None,
        provider: str = "codex",
    ) -> dict[str, Any]:
        """Run the hook command and read its answer."""
        output = io.StringIO()
        body = json.dumps(payload or self.payload()).encode()
        with (
            mock.patch.dict(os.environ, self.env, clear=True),
            mock.patch.object(
                cli_hook.sys, "stdin", io.TextIOWrapper(io.BytesIO(body))
            ),
            contextlib.redirect_stdout(output),
        ):
            code = cli_hook.hook_main(
                [event, "--provider", provider], self.env
            )
        self.assertEqual(code, 0)
        return json.loads(output.getvalue())

    @contextlib.contextmanager
    def reader(self) -> Any:
        """Hold a read that keeps each commit out."""
        with closing(store.connect_ro(store.db_path(self.home))) as conn:
            conn.execute("BEGIN")
            conn.execute("SELECT count(*) FROM source").fetchone()
            yield

    def poller(self) -> cli_serve._Poller:
        """Build a new poller. It starts no learning run."""
        poller = cli_serve._Poller(self.home, self.env, 60.0)
        self.addCleanup(poller.close)
        self.enterContext(mock.patch.object(poller.learner, "tick"))
        return poller

    def step(self, poller: cli_serve._Poller | None = None) -> None:
        """Run one pass and what the poller does after it."""
        poller = poller or self.poller()
        with mock.patch.dict(os.environ, self.env, clear=True):
            poller.step()
            poller._review_tick()

    def files(self) -> list[Path]:
        """List the kept captures."""
        return list(self.folder.iterdir()) if self.folder.exists() else []

    def windows(self, provider: str = "codex") -> list[tuple[int, int]]:
        """Read the line windows of the saved requests."""
        return [
            tuple(row)
            for row in self.conn.execute(
                "SELECT from_line,through_line FROM review_request "
                "WHERE provider=? ORDER BY from_line",
                (provider,),
            )
        ]

    def logs(self, event: str) -> list[dict[str, Any]]:
        """Read the log lines of one event or command."""
        text = (self.home / "calls.jsonl").read_text()
        rows = [json.loads(row) for row in text.splitlines()]
        return [r for r in rows if event in (r.get("event"), r.get("cmd"))]

    def failed_cursor(self) -> dict[str, Any]:
        """Run the compaction of a Cursor chat whose import is refused."""
        payload = self.cursor_payload()
        with mock.patch.object(
            cursor_import, "run", side_effect=sqlite3.OperationalError
        ):
            return self.hook("pre-compact", payload, "cursor")

    def new_session(self) -> dict[str, Any]:
        """Write a session that no pass has indexed, and its payload."""
        records = [codex_meta("user", NEW), *self.records[1:]]
        records[0]["payload"]["session_id"] = NEW
        path = self.write(rollout(NEW), records)
        return self.payload() | {
            "session_id": NEW,
            "transcript_path": str(path),
        }
