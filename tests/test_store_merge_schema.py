"""Muninn upgrades a store or a bundle of schema 4 with no manual step.

Synthetic stores, temp homes and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest import mock

from muninn import cli, cli_core, store, store_schema
from tests.store_merge_support import (
    MINE_WORD,
    OLD_HOME,
    OLD_WORD,
    MergeCase,
    fix_manifest,
    journal,
    old_bundle,
    schema4_store,
)
from tests.store_move_support import rows, sha

SNAPSHOT = "muninn.sqlite.pre-upgrade-schema4"
ORIGIN_TABLES = ("source", "tombstone", "scrub_record")


def layout(conn: sqlite3.Connection) -> list[tuple[Any, ...]]:
    """Return the type, name and SQL of each schema object.

    Args:
        conn: An open store.

    Returns:
        One sorted tuple for each object.
    """
    found = conn.execute(
        "SELECT type, name, sql FROM sqlite_schema ORDER BY type, name"
    )
    return [tuple(row) for row in found]


class MergeSchemaTests(MergeCase):
    """Muninn upgrades an older schema and refuses a newer one."""

    def test_an_old_bundle_is_upgraded_and_merged(self) -> None:
        old = self.tmp / "old"
        old_bundle(old)
        before = sha(old / "muninn.sqlite")
        self.colleague()
        out = self.merge(bundle=old)
        origin = hashlib.sha256(OLD_HOME.encode()).hexdigest()[:12]
        self.assertEqual(out["origin"], origin)
        self.assertEqual(out["label"], "olduser")
        self.assertEqual(self.origins_of(OLD_WORD), {origin})
        self.assertTrue(self.hits(MINE_WORD))
        self.assertEqual(sha(old / "muninn.sqlite"), before)
        names = {p.name for p in self.home.iterdir()}
        stores = {name for name in names if name.startswith("muninn.sqlite")}
        self.assertEqual(stores, {"muninn.sqlite"})

    def test_an_old_bundle_moves_with_a_plain_import(self) -> None:
        old = self.tmp / "old"
        old_bundle(old)
        self.computer_b()
        self.ok("import", str(old))
        self.assertEqual(self.origins_of(OLD_WORD), {"local"})
        version = rows(self.home, "PRAGMA user_version")
        self.assertEqual(version, [(store_schema.SCHEMA_VERSION,)])

    def test_a_schema_4_store_is_upgraded_on_first_use(self) -> None:
        self.assertGreater(store_schema.SCHEMA_VERSION, 4)
        self.computer_b()
        self.home.mkdir(mode=0o700)
        schema4_store(store.db_path(self.home), OLD_WORD)
        self.assertEqual(self.origins_of(OLD_WORD), {"local"})
        version = rows(self.home, "PRAGMA user_version")
        self.assertEqual(version, [(store_schema.SCHEMA_VERSION,)])
        self.ok("ingest")
        self.assertEqual(self.origins_of(OLD_WORD), {"local"})

    def test_the_upgrade_keeps_a_schema_4_copy(self) -> None:
        self.computer_b()
        self.home.mkdir(mode=0o700)
        db = store.db_path(self.home)
        schema4_store(db, OLD_WORD)
        before = sha(db)
        self.assertEqual(self.origins_of(OLD_WORD), {"local"})
        copy = self.home / SNAPSHOT
        self.assertTrue(copy.is_file())
        self.assertEqual(copy.stat().st_mode & 0o777, 0o600)
        self.assertTrue(SNAPSHOT.startswith(store.PRE_UPGRADE_PREFIX))
        uri = copy.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            check = conn.execute("PRAGMA integrity_check").fetchone()[0]
        self.assertEqual((version, check), (4, "ok"))
        kept = sha(copy)
        self.assertNotEqual(sha(db), before)
        self.ok("ingest")
        self.assertEqual(sha(copy), kept)

    def old_store(self) -> Path:
        """Make computer B with a schema 4 store.

        Returns:
            The path of the store.
        """
        self.computer_b()
        self.home.mkdir(mode=0o700)
        db = store.db_path(self.home)
        schema4_store(db, OLD_WORD)
        return db

    def test_a_busy_lock_stops_the_upgrade(self) -> None:
        db = self.old_store()
        before = sha(db)
        with (
            store.writer_lock(self.home, wait_s=0),
            mock.patch.object(cli_core, "WRITER_WAIT_S", 0),
        ):
            code, _, _ = self.muninn("search", OLD_WORD, "--all-projects")
        self.assertEqual(code, 4)
        self.assertEqual(sha(db), before)
        self.assertFalse((self.home / SNAPSHOT).exists())

    def test_a_failed_copy_stops_the_upgrade(self) -> None:
        db = self.old_store()
        (self.home / SNAPSHOT).mkdir()
        before = sha(db)
        for argv in (("ingest",), ("search", OLD_WORD, "--all-projects")):
            with self.subTest(argv=argv):
                code, _, _ = self.muninn(*argv)
                self.assertEqual(code, 4)
                self.assertEqual(sha(db), before)
        self.assertTrue((self.home / SNAPSHOT).is_dir())
        self.assertEqual(rows(self.home, "PRAGMA user_version"), [(4,)])

    def hook(self, event: str, payload: dict[str, Any]) -> tuple[int, str]:
        """Run one Claude hook in process from the project folder.

        Args:
            event: The hook event, ``session-start`` or ``prompt``.
            payload: The JSON payload on stdin.

        Returns:
            The exit code and the stdout text.
        """
        out = io.StringIO()
        raw = io.BytesIO(json.dumps(payload).encode())
        cwd = Path.cwd()
        with (
            mock.patch("sys.stdin", io.TextIOWrapper(raw)),
            mock.patch("sys.stdout", out),
            mock.patch.dict(os.environ, self.env, clear=True),
        ):
            os.chdir(self.repo)
            try:
                code = cli.main(["hook", event, "--provider", "claude"])
            finally:
                os.chdir(cwd)
        return code, out.getvalue()

    def test_a_hook_exits_0_on_a_busy_old_store(self) -> None:
        db = self.old_store()
        before = sha(db)
        base = {"cwd": str(self.repo), "session_id": "sess-now"}
        start = base | {"hook_event_name": "SessionStart"}
        start["source"] = "startup"
        prompt = base | {"hook_event_name": "UserPromptSubmit"}
        prompt["prompt"] = f"what about {OLD_WORD} again"
        calls = (("session-start", start), ("prompt", prompt))
        for event, payload in calls:
            with (
                self.subTest(event=event),
                store.writer_lock(self.home, wait_s=0),
                mock.patch.object(cli_core, "WRITER_WAIT_S", 0),
            ):
                code, out = self.hook(event, payload)
                self.assertEqual(code, 0)
                self.assertIsInstance(json.loads(out), dict)
        self.assertEqual(sha(db), before)
        self.assertFalse((self.home / SNAPSHOT).exists())

    def test_each_origin_column_defaults_to_local(self) -> None:
        old = self.tmp / "old.sqlite"
        schema4_store(old, OLD_WORD)
        width: dict[str, int] = {}
        with closing(sqlite3.connect(old)) as conn:
            for name in ORIGIN_TABLES:
                info = conn.execute(f"PRAGMA table_info({name})")
                width[name] = len(info.fetchall())
        with closing(store.connect_rw(old)) as conn:
            for name in ORIGIN_TABLES:
                with self.subTest(table=name):
                    info = conn.execute(f"PRAGMA table_info({name})")
                    added = info.fetchall()[width[name] :]
                    defaults = [row[4] for row in added]
                    self.assertIn("'local'", defaults)

    def test_the_upgrade_keeps_the_old_columns_in_place(self) -> None:
        old = self.tmp / "old.sqlite"
        schema4_store(old, OLD_WORD)
        sql = (
            "SELECT name FROM sqlite_schema WHERE type = 'table'"
            " AND name NOT LIKE 'sqlite_%'"
            " AND sql NOT LIKE 'CREATE VIRTUAL%'"
        )
        before: dict[str, list[Any]] = {}
        with closing(sqlite3.connect(old)) as conn:
            for (name,) in conn.execute(sql).fetchall():
                info = conn.execute(f"PRAGMA table_info({name})")
                before[name] = info.fetchall()
        with closing(store.connect_rw(old)) as conn:
            for name, columns in before.items():
                with self.subTest(table=name):
                    after = conn.execute(
                        f"PRAGMA table_info({name})"
                    ).fetchall()
                    after = [tuple(row) for row in after]
                    self.assertEqual(after[: len(columns)], columns)

    def test_the_upgrade_marks_the_new_version(self) -> None:
        db = self.old_store()
        with (
            store.writer_lock(self.home, wait_s=0),
            closing(store.connect_rw(db)) as conn,
        ):
            meta = conn.execute("SELECT version FROM store_meta").fetchone()
            user = conn.execute("PRAGMA user_version").fetchone()
        self.assertEqual(meta[0], store_schema.SCHEMA_VERSION)
        self.assertEqual(user[0], store_schema.SCHEMA_VERSION)
        self.assertEqual(self.origins_of(OLD_WORD), {"local"})

    def test_a_new_store_has_the_upgraded_layout(self) -> None:
        old = self.tmp / "old.sqlite"
        schema4_store(old, OLD_WORD)
        with closing(store.connect_rw(old)) as conn:
            upgraded = layout(conn)
        new = self.tmp / "new.sqlite"
        with closing(store.connect_rw(new)) as conn:
            fresh = layout(conn)
        self.assertEqual(upgraded, fresh)

    def test_a_newer_bundle_is_refused(self) -> None:
        self.export()
        db = self.bundle / "muninn.sqlite"
        with closing(sqlite3.connect(db, isolation_level=None)) as conn:
            newer = store_schema.SCHEMA_VERSION + 1
            conn.execute(f"PRAGMA user_version={newer}")
        fix_manifest(self.bundle)
        self.colleague()
        before = sha(store.db_path(self.home))
        kept = journal(self.home)
        code, out, _ = self.muninn("import", str(self.bundle), "--merge")
        self.assertEqual((code, out["error"]), (2, "bundle_invalid"))
        self.assertEqual(sha(store.db_path(self.home)), before)
        self.assertEqual(journal(self.home), kept)

    def test_a_schema_3_bundle_names_the_release(self) -> None:
        self.export()
        db = self.bundle / "muninn.sqlite"
        db.unlink()
        with closing(sqlite3.connect(db, isolation_level=None)) as conn:
            conn.execute(
                "CREATE TABLE store_meta(singleton INTEGER PRIMARY KEY,"
                " format TEXT, version INTEGER)"
            )
            conn.execute(
                "INSERT INTO store_meta VALUES (1, 'muninn-knowledge', 3)"
            )
            conn.execute("PRAGMA user_version=3")
        fix_manifest(self.bundle)
        self.colleague()
        before = sha(store.db_path(self.home))
        code, out, _ = self.muninn("import", str(self.bundle), "--merge")
        self.assertEqual((code, out["error"]), (2, "bundle_invalid"))
        self.assertTrue(out["release"])
        self.assertIn(out["release"], store.OLD_STORE_TEXT)
        self.assertEqual(sha(store.db_path(self.home)), before)


if __name__ == "__main__":
    unittest.main()
