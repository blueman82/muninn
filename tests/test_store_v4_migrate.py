"""Schema 4: the first writer open migrates schema-2 and schema-3 stores.

Synthetic stores, synthetic rollouts and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from install import installer as co
from muninn import classify, store, store_text
from tests.ingest_support import TID, IngestCase, line, rollout
from tests.store_support import assert_private
from tests.store_v2_support import (
    add_v2_event,
    add_v2_scope,
    add_v2_source,
    make_v2_store,
)
from tests.store_v3_support import (
    add_v3_event,
    add_v3_scope,
    add_v3_source,
    make_v3_store,
    open_raw,
)
from tests.test_classify import codex_meta, reply, user_msg
from tests.test_install_snapshot import SnapshotCase

OLD = "an old prompt from before the upgrade"
REDACTED = "[redacted:secret]"
TOKEN = "hunter2" + "Qz" * 8
PROMPT = f"password={TOKEN} please keep it"


def add_new_kinds(conn: sqlite3.Connection, source: int, scope: int) -> None:
    """Insert a tool output event and a reasoning event.

    Args:
        conn: Writer connection to a schema-4 store.
        source: The owning source.
        scope: The owning scope.
    """
    for number, role, kind in (
        (40, "user", "tool_output"),
        (41, "assistant", "reasoning"),
    ):
        event: dict[str, object] = {
            "source_id": source,
            "line": number,
            "part": 1,
            "byte_offset": 0,
            "line_sha256": "h",
            "seq": number,
            "ts": None,
            "role": role,
            "kind": kind,
            "tag": None,
            "scope_id": scope,
            "cwd": "/repo",
            "parent_event_id": None,
            "flags": 0,
        }
        store_text.add_event(conn, event, f"{kind} text")


def kinds(conn: sqlite3.Connection) -> set[str]:
    """Return the kinds of the stored events.

    Args:
        conn: Any connection to the store.

    Returns:
        The set of kinds.
    """
    return {row[0] for row in conn.execute("SELECT kind FROM event")}


class MigrateTests(unittest.TestCase):
    """A known older store becomes a schema-4 store with every row."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(os.path.realpath(tmp.name)) / "home"
        self.path = store.db_path(self.home)

    def test_schema_version_is_4(self) -> None:
        self.assertEqual(store.SCHEMA_VERSION, 4)

    def test_schema_3_store_keeps_rows_and_takes_new_kinds(self) -> None:
        make_v3_store(self.path)
        with closing(open_raw(self.path)) as conn:
            scope = add_v3_scope(conn)
            source = add_v3_source(
                conn, "thr-old", "thr-old.jsonl", status="missing"
            )
            event = add_v3_event(
                conn, (source, scope), b'{"n":2}', 2, REDACTED, flags=2
            )
        with closing(store.connect_rw(self.path, fullfsync=False)) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            self.assertEqual(version, store.SCHEMA_VERSION)
            row = conn.execute(
                "SELECT text, flags FROM event WHERE id = ?", (event,)
            ).fetchone()
            self.assertEqual(tuple(row), (REDACTED, 2))
            archived = store_text.archived(conn, source, 2)
            self.assertEqual(archived, b'{"n":2}')
            add_new_kinds(conn, source, scope)
            self.assertLessEqual({"tool_output", "reasoning"}, kinds(conn))

    def test_schema_2_store_migrates_to_schema_4(self) -> None:
        make_v2_store(self.path)
        with closing(open_raw(self.path)) as conn:
            scope = add_v2_scope(conn)
            source = add_v2_source(conn, "thr-old", status="missing")
            event = add_v2_event(conn, source, scope, 2, OLD)
        with closing(store.connect_rw(self.path, fullfsync=False)) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            self.assertEqual(version, store.SCHEMA_VERSION)
            text = conn.execute(
                "SELECT text FROM event WHERE id = ?", (event,)
            ).fetchone()[0]
            self.assertEqual(text, OLD)
            add_new_kinds(conn, source, scope)
            self.assertLessEqual({"tool_output", "reasoning"}, kinds(conn))


class RedactedEventTests(IngestCase):
    """A redacted event gets its full text when its transcript is there."""

    def old_store(self) -> sqlite3.Connection:
        """Replace the store of the case with an empty schema-3 store.

        Returns:
            A raw connection to the new store, for setup.
        """
        self.conn.close()
        db = store.db_path(self.home)
        db.unlink()
        make_v3_store(db)
        return open_raw(db)

    def reopen(self) -> None:
        """Open the store as a writer, which migrates it."""
        self.conn = store.connect_rw(store.db_path(self.home), fullfsync=False)
        self.addCleanup(self.conn.close)

    def test_event_of_an_active_source_gets_its_full_text(self) -> None:
        records = [codex_meta("user", TID), user_msg(1, PROMPT)]
        records.append(reply(2, "kept it"))
        path = self.write(rollout(), records)
        lines = [line(record).rstrip(b"\n") for record in records]
        st = path.stat()
        with closing(self.old_store()) as conn:
            scope = add_v3_scope(conn, "/work/repo")
            source = add_v3_source(
                conn,
                TID,
                rollout(),
                stat=(st.st_ino, st.st_size, st.st_mtime_ns),
                first=classify.record_hash(lines[0]),
                cursor=(st.st_size, 3),
            )
            owner = (source, scope)
            add_v3_event(conn, owner, lines[1], 2, REDACTED, flags=2)
            add_v3_event(conn, owner, lines[2], 3, "kept it", kind="reply")
        self.reopen()
        self.run_ingest()
        texts = [(event[0], event[3]) for event in self.events()]
        self.assertEqual(texts, [(2, PROMPT), (3, "kept it")])
        numbers = [
            row[0]
            for row in self.conn.execute(
                "SELECT line FROM source_line ORDER BY line"
            )
        ]
        self.assertEqual(numbers, [1, 2, 3])

    def test_event_of_a_missing_source_keeps_its_text(self) -> None:
        with closing(self.old_store()) as conn:
            scope = add_v3_scope(conn)
            source = add_v3_source(
                conn, "thr-gone", "thr-gone.jsonl", status="missing"
            )
            add_v3_event(conn, (source, scope), b'{"n":2}', 2, REDACTED)
        self.reopen()
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(version, 4)
        self.run_ingest()
        self.assertEqual(
            [event[3] for event in self.events("thr-gone")], [REDACTED]
        )


class InstallerCopyTests(SnapshotCase):
    """An upgrade keeps a private copy of a schema-3 store."""

    def test_upgrade_copies_a_schema_3_store_then_migrates_it(self) -> None:
        self.store.unlink()
        make_v3_store(self.store)
        with closing(open_raw(self.store)) as conn:
            scope = add_v3_scope(conn)
            source = add_v3_source(
                conn, "thr-old", "thr-old.jsonl", status="missing"
            )
            owner = (source, scope)
            event = add_v3_event(conn, owner, b'{"n":2}', 2, OLD)
        co.install(self.ctx, self.w.repo, self.sha2)
        assert_private(self, self.snap)
        with closing(open_raw(self.snap)) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            kept = conn.execute(
                "SELECT text FROM event WHERE id = ?", (event,)
            ).fetchone()[0]
        self.assertEqual((version, kept), (3, OLD))
        with closing(store.connect_ro(self.store)) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            text = conn.execute(
                "SELECT text FROM event WHERE id = ?", (event,)
            ).fetchone()[0]
        self.assertEqual((version, text), (store.SCHEMA_VERSION, OLD))
        self.assertEqual(self.record()["snapshot"]["name"], self.snap.name)


if __name__ == "__main__":
    unittest.main()
