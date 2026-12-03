"""Store format: each text kept once, hash keys and the raw line archive.

Synthetic Codex rollouts in temp dirs only. Nothing touches a live data
dir or provider root.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import unittest
import zlib
from contextlib import closing
from typing import Any

from muninn import (
    classify,
    cli_rebuild,
    ingest,
    obs_stats,
    query,
    store,
)
from tests.classify_support import SK, item
from tests.home_support import initialize
from tests.ingest_support import TID, IngestCase, line, primary, rollout
from tests.test_classify import codex_meta, reply, user_msg

TEXT_LABEL = b"muninn-text\x00"
LINE_LABEL = b"muninn-raw-line\x00"
SHARED = "please run the shared check again"
CANARY = "CANARY-FORMAT-" + "z8" * 10
IMAGE = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB" + "Q7" * 20
ENCRYPTED = "gAAAAABencryptedReasoning" + "x9" * 20
OLD_EVENT_COLUMNS = (
    "id",
    "source_id",
    "line",
    "part",
    "byte_offset",
    "line_sha256",
    "seq",
    "ts",
    "role",
    "kind",
    "tag",
    "scope_id",
    "cwd",
    "parent_event_id",
    "flags",
    "text",
)


def raw_bodies(conn: sqlite3.Connection) -> list[bytes]:
    """Return every archived raw line, decompressed.

    Args:
        conn: Any connection to the store.

    Returns:
        The line bytes, one item per ``raw_line`` row.
    """
    return [
        zlib.decompress(row[0])
        for row in conn.execute("SELECT body FROM raw_line")
    ]


def raw_keys(conn: sqlite3.Connection) -> dict[bytes, str]:
    """Map each archived raw line to its key.

    Args:
        conn: Any connection to the store.

    Returns:
        The key of each decompressed line.
    """
    return {
        zlib.decompress(row[1]): row[0]
        for row in conn.execute("SELECT key, body FROM raw_line")
    }


def columns(conn: sqlite3.Connection, table: str) -> list[str]:
    """Return the column names of a table or view, in order.

    Args:
        conn: Any connection to the store.
        table: The table or view name.

    Returns:
        The column names.
    """
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def text_key(conn: sqlite3.Connection, text: str) -> str:
    """Return the key of one stored text.

    Args:
        conn: Any connection to the store.
        text: The stored text.

    Returns:
        The key of its ``event_text`` row.
    """
    row = conn.execute(
        "SELECT key FROM event_text WHERE text = ?", (text,)
    ).fetchone()
    return row[0]


class FormatCase(IngestCase):
    """Ingest fixture plus read helpers for the new store format."""

    def ro(self) -> sqlite3.Connection:
        """Open a reader that closes at test cleanup.

        Returns:
            A read-only store connection.
        """
        conn = store.connect_ro(store.db_path(self.home))
        self.addCleanup(conn.close)
        return conn

    def hits(self, text: str) -> list[int]:
        """Search every project for a text.

        Args:
            text: The search text.

        Returns:
            The ids of the hits.
        """
        got = query.search(self.ro(), text, cwd="/", env={}, all_projects=True)
        return [hit["id"] for hit in got.get("hits", [])]

    def open_raw(self, ref: str) -> dict[str, Any]:
        """Open one event with its raw line.

        Args:
            ref: The event REF.

        Returns:
            The open answer.
        """
        return query.open_event(self.ro(), ref, roots=self.roots, raw=True)

    def one(self, sql: str, *args: object) -> Any:
        """Return the first column of the first row of a query.

        Args:
            sql: The query.
            *args: Bound parameters.

        Returns:
            The value.
        """
        return self.conn.execute(sql, args).fetchone()[0]


class SchemaTests(FormatCase):
    """The new schema version and its tables."""

    def test_new_version_and_tables(self) -> None:
        self.assertGreater(store.SCHEMA_VERSION, 2)
        version = self.one("PRAGMA user_version")
        self.assertEqual(version, store.SCHEMA_VERSION)
        meta = self.conn.execute("SELECT * FROM store_meta").fetchall()
        self.assertEqual(
            [tuple(row) for row in meta],
            [(1, "muninn-knowledge", store.SCHEMA_VERSION)],
        )
        found = columns(self.conn, "event_text")
        self.assertEqual(found, ["id", "key", "text"])
        found = columns(self.conn, "raw_line")
        self.assertEqual(found, ["id", "key", "body"])
        found = columns(self.conn, "event")
        for name in (*OLD_EVENT_COLUMNS, "text_id"):
            self.assertIn(name, found)


class SharedTextTests(FormatCase):
    """Events that have the same text share one stored text."""

    def test_same_text_is_stored_once(self) -> None:
        self.write(
            rollout(),
            [
                codex_meta("user", TID),
                user_msg(1, SHARED),
                reply(2, "first answer"),
                user_msg(3, SHARED),
            ],
        )
        self.write(
            rollout("thr-b"),
            [codex_meta("user", "thr-b"), user_msg(1, SHARED)],
        )
        self.run_ingest()
        events = "SELECT count(*) FROM event WHERE text = ?"
        self.assertEqual(self.one(events, SHARED), 3)
        texts = "SELECT count(*) FROM event_text WHERE text = ?"
        self.assertEqual(self.one(texts, SHARED), 1)
        ids = "SELECT count(DISTINCT text_id) FROM event WHERE text = ?"
        self.assertEqual(self.one(ids, SHARED), 1)
        lines = [e[0] for e in self.events() if e[3] == SHARED]
        self.assertEqual(lines, [2, 4])
        self.assertTrue(self.hits("shared check"))

    def test_keys_are_labelled_plain_hashes(self) -> None:
        records = [codex_meta("user", TID), user_msg(1, SHARED)]
        self.write(rollout(), records)
        self.run_ingest()
        first = text_key(self.conn, SHARED)
        labelled = hashlib.sha256(TEXT_LABEL + SHARED.encode())
        self.assertEqual(first, labelled.hexdigest())
        plain = hashlib.sha256(SHARED.encode()).hexdigest()
        self.assertNotEqual(first, plain)
        body = line(records[1]).rstrip(b"\n")
        first_raw = raw_keys(self.conn)[body]
        labelled = hashlib.sha256(LINE_LABEL + body)
        self.assertEqual(first_raw, labelled.hexdigest())
        self.assertNotEqual(first_raw, classify.record_hash(body))
        other = self.tmp / "other-home"
        store.ensure_private_dir(other)
        with closing(store.connect_rw(store.db_path(other))) as conn:
            ingest.ingest(conn, self.roots)
            second = text_key(conn, SHARED)
            second_raw = raw_keys(conn)[body]
        self.assertEqual(second, first)
        self.assertEqual(second_raw, first_raw)
        for home in (self.home, other):
            self.assertFalse((home / "tombstone.key").exists())

    def test_stats_count_texts_and_raw_lines(self) -> None:
        records = [
            codex_meta("user", TID),
            user_msg(1, SHARED),
            user_msg(2, SHARED),
        ]
        self.write(rollout(), records)
        self.run_ingest()
        out = obs_stats.stats(self.ro(), self.home, {})
        self.assertEqual(out["distinct_texts"], 1)
        self.assertEqual(out["raw_lines"], 3)


class RawLineTests(FormatCase):
    """Ingest keeps each raw transcript line, also the fields it skips."""

    def test_every_line_is_archived_with_fields_not_parsed(self) -> None:
        prompt = user_msg(1, "plain prompt")
        prompt["toolUseResult"] = {"stdout": f"{CANARY} from a tool"}
        records = [codex_meta("user", TID), prompt, reply(2, "an answer")]
        self.write(rollout(), records)
        self.run_ingest()
        bodies = raw_bodies(self.conn)
        for record in records:
            self.assertIn(line(record).rstrip(b"\n"), bodies)
        self.assertEqual(len(bodies), 3)

    def test_open_raw_works_without_the_transcript(self) -> None:
        records = primary()
        path = self.write(rollout(), records)
        self.run_ingest()
        path.unlink()
        self.run_ingest()
        out = self.open_raw(f"codex:{TID}:2.1")
        self.assertEqual(out["provenance"]["source_status"], "missing")
        self.assertNotIn("error", out)
        self.assertEqual(out["raw"], line(records[1]).rstrip(b"\n").decode())

    def test_images_and_encrypted_reasoning_kept_but_not_indexed(
        self,
    ) -> None:
        prompt = user_msg(1, "look at this picture", images=1)
        for block in prompt["payload"]["content"]:
            if block["type"] == "input_image":
                block["image_url"] = f"data:image/png;base64,{IMAGE}"
        thought = item(
            {
                "type": "reasoning",
                "id": "rs",
                "summary": [],
                "encrypted_content": ENCRYPTED,
            },
            2,
        )
        records = [codex_meta("user", TID), prompt, thought, reply(3, "done")]
        self.write(rollout(), records)
        self.run_ingest()
        bodies = raw_bodies(self.conn)
        self.assertTrue(any(IMAGE.encode() in b for b in bodies))
        self.assertTrue(any(ENCRYPTED.encode() in b for b in bodies))
        self.assertTrue(self.hits("picture"))
        self.assertEqual(self.hits(IMAGE), [])
        self.assertEqual(self.hits(ENCRYPTED), [])

    def test_line_with_a_secret_is_not_archived(self) -> None:
        clean = user_msg(1, "clean prompt")
        clean["toolUseResult"] = {"stdout": f"key {SK}"}
        records = [
            codex_meta("user", TID),
            clean,
            user_msg(2, f"my key {SK}"),
        ]
        path = self.write(rollout(), records)
        self.run_ingest()
        bodies = raw_bodies(self.conn)
        self.assertIn(line(records[0]).rstrip(b"\n"), bodies)
        self.assertFalse(any(SK.encode() in b for b in bodies))
        self.assertIs(self.open_raw(f"codex:{TID}:3.1")["raw_redacted"], True)
        path.unlink()
        self.run_ingest()
        out = self.open_raw(f"codex:{TID}:2.1")
        self.assertNotIn("raw", out)
        self.assertEqual(out["error"], "raw_unavailable")


class RebuildTests(FormatCase):
    """A rebuild keeps the stored texts and the archived lines."""

    def test_rebuild_keeps_texts_and_archived_lines(self) -> None:
        records = primary()
        path = self.write(rollout(), records)
        self.run_ingest()
        path.unlink()
        self.run_ingest()
        texts = self.one("SELECT count(*) FROM event_text")
        bodies = sorted(raw_bodies(self.conn))
        self.assertTrue(bodies)
        self.conn.close()
        initialize(self.home)
        roots = {key: str(value) for key, value in self.roots.items()}
        env = {"MUNINN_ROOTS": json.dumps(roots)}
        cli_rebuild._run(env, self.home, cli_rebuild._Status())
        conn = self.ro()
        count = conn.execute("SELECT count(*) FROM event_text").fetchone()[0]
        self.assertEqual(count, texts)
        self.assertEqual(sorted(raw_bodies(conn)), bodies)
        out = self.open_raw(f"codex:{TID}:2.1")
        self.assertEqual(out["provenance"]["source_status"], "missing")
        self.assertEqual(out["raw"], line(records[1]).rstrip(b"\n").decode())


if __name__ == "__main__":
    unittest.main()
