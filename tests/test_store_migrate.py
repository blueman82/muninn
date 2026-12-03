"""Migration of a schema-2 store to the new store format.

The tests build each store in a temp dir from the frozen schema-2 DDL.
Nothing touches a live data dir or provider root.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
import zlib
from contextlib import closing
from pathlib import Path

from muninn import classify, ingest, query, store
from tests.classify_support import GHP
from tests.ingest_support import line, rollout
from tests.store_v2_support import (
    V2_SHAPES,
    add_v2_event,
    add_v2_scope,
    add_v2_source,
    fingerprint,
    make_v2_store,
    open_raw,
)
from tests.test_classify import codex_meta, reply, user_msg

SHARED = "please run the shared check again"
KEPT = "missing source keeps this text"
MISSING = "0e0eff90-0000-4000-8000-000000000005"
LIVE = "0199cccc-0000-4000-8000-000000000003"
EVENT_SQL = (
    "SELECT id, source_id, line, part, byte_offset, line_sha256, seq, ts,"
    " role, kind, tag, scope_id, cwd, parent_event_id, flags, text"
    " FROM event ORDER BY id"
)
SOURCE_SQL = (
    "SELECT id, provider, thread_id, session_root, status, root, path"
    " FROM source ORDER BY id"
)


def table(conn: sqlite3.Connection, sql: str) -> list[tuple[object, ...]]:
    """Return all rows of a query as plain tuples.

    Args:
        conn: Any connection.
        sql: The query.

    Returns:
        The rows.
    """
    return [tuple(row) for row in conn.execute(sql)]


def archived(conn: sqlite3.Connection) -> set[bytes]:
    """Return every archived raw line, decompressed.

    Args:
        conn: Any connection to a migrated store.

    Returns:
        The line bytes.
    """
    rows = conn.execute("SELECT body FROM raw_line")
    return {zlib.decompress(row[0]) for row in rows}


def body(data: bytes) -> bytes:
    """Return a transcript line without its line end.

    Args:
        data: The line as written to the file.

    Returns:
        The line bytes that the archive keeps.
    """
    return data.rstrip(b"\r\n")


class MigrationCase(unittest.TestCase):
    """A temp home with a schema-2 store and empty provider roots."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.home = self.tmp / "home"
        self.db = store.db_path(self.home)
        self.roots = {
            "codex-sessions": self.tmp / "codex" / "sessions",
            "codex-archived": self.tmp / "codex" / "archived_sessions",
            "claude-projects": self.tmp / "claude" / "projects",
        }
        for path in self.roots.values():
            path.mkdir(parents=True)
        make_v2_store(self.db)

    def fill(self) -> list[int]:
        """Add a live and a missing source whose events share a text.

        Returns:
            The event ids, in insert order.
        """
        with closing(open_raw(self.db)) as conn:
            scope = add_v2_scope(conn)
            live = add_v2_source(conn, "thr-a")
            gone = add_v2_source(conn, MISSING, status="missing")
            return [
                add_v2_event(conn, live, scope, 2, SHARED),
                add_v2_event(conn, gone, scope, 2, SHARED, flags=1),
                add_v2_event(conn, gone, scope, 3, KEPT, kind="reply"),
            ]

    def writer(self) -> sqlite3.Connection:
        """Open the store for writing. Test cleanup closes it.

        Returns:
            The writer connection.
        """
        conn = store.connect_rw(self.db, fullfsync=False)
        self.addCleanup(conn.close)
        return conn

    def reader(self) -> sqlite3.Connection:
        """Open the store read-only. Test cleanup closes it.

        Returns:
            The reader connection.
        """
        conn = store.connect_ro(self.db)
        self.addCleanup(conn.close)
        return conn


class MigrateTests(MigrationCase):
    """The first writer open migrates a schema-2 store in place."""

    def test_fixture_has_a_known_schema_2_layout(self) -> None:
        with closing(open_raw(self.db)) as conn:
            self.assertIn(fingerprint(conn), V2_SHAPES)
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(version, 2)

    def test_writer_open_migrates_and_keeps_every_row(self) -> None:
        ids = self.fill()
        with closing(open_raw(self.db)) as conn:
            events, sources = table(conn, EVENT_SQL), table(conn, SOURCE_SQL)
        conn = self.writer()
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(version, store.SCHEMA_VERSION)
        meta = table(conn, "SELECT * FROM store_meta")
        self.assertEqual(meta, [(1, "muninn-knowledge", store.SCHEMA_VERSION)])
        self.assertEqual(table(conn, EVENT_SQL), events)
        self.assertEqual(table(conn, SOURCE_SQL), sources)
        count = "SELECT count(*) FROM event_text WHERE text = ?"
        self.assertEqual(conn.execute(count, (SHARED,)).fetchone()[0], 1)
        total = conn.execute("SELECT count(*) FROM event_text").fetchone()[0]
        self.assertEqual(total, 2)
        got = query.search(
            self.reader(), "keeps", cwd="/", env={}, all_projects=True
        )
        self.assertIn(ids[2], [hit["id"] for hit in got["hits"]])
        opened = query.open_event(self.reader(), str(ids[2]), roots=self.roots)
        self.assertEqual(opened["text"], KEPT)
        self.assertEqual(opened["provenance"]["source_status"], "missing")

    def test_second_open_changes_nothing(self) -> None:
        self.fill()
        self.assertGreater(store.SCHEMA_VERSION, 2)
        conn = self.writer()
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(version, store.SCHEMA_VERSION)
        conn.close()
        before = self.db.read_bytes()
        self.writer().close()
        self.assertEqual(self.db.read_bytes(), before)

    def test_reader_refuses_schema_2_and_changes_nothing(self) -> None:
        self.fill()
        before = self.db.read_bytes()
        with self.assertRaisesRegex(
            store.StoreUnavailableError, "^cutover_required$"
        ):
            self.reader()
        self.assertEqual(self.db.read_bytes(), before)

    def test_unknown_schema_2_layout_is_refused_unchanged(self) -> None:
        self.fill()
        with closing(open_raw(self.db)) as conn:
            conn.execute("CREATE TABLE extra (x)")
        before = self.db.read_bytes()
        with self.assertRaisesRegex(
            store.StoreUnavailableError, "^cutover_required$"
        ):
            self.writer()
        self.assertEqual(self.db.read_bytes(), before)

    def test_migration_needs_no_key(self) -> None:
        self.fill()
        tag = "ev2:" + "00" * 32
        with closing(open_raw(self.db)) as conn:
            conn.execute(
                "INSERT INTO tombstone(created_at, provider, level,"
                " thread_id, line, line_sha256)"
                " VALUES (0, 'codex', 'line', 't', 0, ?)",
                (tag,),
            )
        self.assertFalse((self.home / "tombstone.key").exists())
        conn = self.writer()
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        self.assertGreater(version, 2)
        self.assertEqual(version, store.SCHEMA_VERSION)
        names = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master")
        }
        self.assertIn("event_text", names)
        tags = table(conn, "SELECT line_sha256 FROM tombstone")
        self.assertEqual(tags, [(tag,)])
        self.assertFalse((self.home / "tombstone.key").exists())


class BackfillTests(MigrationCase):
    """Ingest archives the old lines of a live source after migration."""

    def live_source(
        self, prompt: str = "q one"
    ) -> tuple[Path, list[bytes], list[str], int, int]:
        """Write a live rollout and its schema-2 source, read to the end.

        Args:
            prompt: The text of the prompt on line 2.

        Returns:
            The path, the lines, their hashes, the source and the scope.
        """
        records = [
            codex_meta("user", LIVE),
            user_msg(1, prompt),
            reply(2, "a one"),
        ]
        lines = [line(record) for record in records]
        path = self.roots["codex-sessions"] / rollout(LIVE)
        path.parent.mkdir(parents=True)
        path.write_bytes(b"".join(lines))
        info = path.stat()
        offsets = [sum(len(b) for b in lines[:n]) for n in range(3)]
        hashes = [classify.record_hash(b) for b in lines]
        with closing(open_raw(self.db)) as conn:
            scope = add_v2_scope(conn)
            source = add_v2_source(conn, LIVE, path=rollout(LIVE))
            conn.execute(
                "UPDATE source SET first_line_sha256=?, ino=?, size=?,"
                " mtime_ns=?, cursor_bytes=?, cursor_line=3,"
                " anchor_offset=?, anchor_sha256=?, classifier_version=?"
                " WHERE id=?",
                (
                    hashes[0],
                    info.st_ino,
                    info.st_size,
                    info.st_mtime_ns,
                    info.st_size,
                    offsets[2],
                    hashes[2],
                    classify.CLASSIFIER_VERSION,
                    source,
                ),
            )
        self.offsets = offsets
        return path, lines, hashes, source, scope

    def test_old_lines_get_archived_then_open_raw_needs_no_file(
        self,
    ) -> None:
        path, lines, hashes, source, scope = self.live_source()
        with closing(open_raw(self.db)) as conn:
            conn.execute(
                "INSERT INTO event(source_id, line, part, byte_offset,"
                " line_sha256, seq, role, kind, scope_id, text)"
                " VALUES (?, 2, 1, ?, ?, 1, 'user', 'prompt', ?, 'q one')",
                (source, self.offsets[1], hashes[1], scope),
            )
        conn = self.writer()
        ingest.ingest(conn, self.roots)
        bodies = archived(conn)
        for data in lines:
            self.assertIn(body(data), bodies)
        path.unlink()
        ingest.ingest(conn, self.roots)
        out = query.open_event(
            self.reader(), f"codex:{LIVE}:2.1", roots=self.roots, raw=True
        )
        self.assertEqual(out["provenance"]["source_status"], "missing")
        self.assertEqual(out["raw"], body(lines[1]).decode())

    def test_backfill_skips_a_tombstoned_line(self) -> None:
        _, lines, hashes, _, _ = self.live_source()
        with closing(open_raw(self.db)) as conn:
            conn.execute(
                "INSERT INTO tombstone(created_at, provider, level,"
                " thread_id, line, line_sha256)"
                " VALUES (0, 'codex', 'line', ?, 2, ?)",
                (LIVE, hashes[1]),
            )
        conn = self.writer()
        ingest.ingest(conn, self.roots)
        bodies = archived(conn)
        self.assertNotIn(body(lines[1]), bodies)
        self.assertFalse(any(b"q one" in data for data in bodies))
        self.assertIn(body(lines[0]), bodies)
        self.assertIn(body(lines[2]), bodies)
        count = "SELECT count(*) FROM event WHERE line = 2"
        self.assertEqual(conn.execute(count).fetchone()[0], 0)

    def test_backfill_skips_an_old_line_with_a_secret(self) -> None:
        _, lines, _, _, _ = self.live_source(f"my token {GHP} here")
        conn = self.writer()
        ingest.ingest(conn, self.roots)
        bodies = archived(conn)
        self.assertNotIn(body(lines[1]), bodies)
        self.assertFalse(any(GHP.encode() in data for data in bodies))
        self.assertIn(body(lines[0]), bodies)
        self.assertIn(body(lines[2]), bodies)


if __name__ == "__main__":
    unittest.main()
