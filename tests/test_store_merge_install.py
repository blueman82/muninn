"""The installer upgrades a schema 4 store under its own writer lock.

Temp homes and synthetic stores only.
"""

from __future__ import annotations

import sqlite3
import unittest
from contextlib import closing
from pathlib import Path

from install import cutover, rollback, snapshot
from install.context import StepFailedError
from install.record import Record
from muninn import store, store_schema
from tests.installer_support import World
from tests.store_merge_support import OLD_WORD, schema4_store
from tests.store_move_support import sha

SNAPSHOT = "muninn.sqlite.pre-upgrade-schema4"


def version(path: Path) -> int:
    """Return the user version of a database file.

    Args:
        path: The database file.

    Returns:
        The value of ``PRAGMA user_version``.
    """
    uri = path.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])


class InstallUpgradeTests(unittest.TestCase):
    """An install upgrade finds a store of schema 4."""

    def setUp(self) -> None:
        self.world = World(self)
        self.ctx = self.world.ctx(upgrade=True)
        self.ctx.rdir.mkdir(parents=True)
        self.ctx.data.mkdir(parents=True)
        self.ctx.data.chmod(0o700)
        self.db = store.db_path(self.ctx.data)
        schema4_store(self.db, OLD_WORD)
        self.record: Record = {"sha": self.world.sha}

    def test_the_installer_upgrades_a_schema_4_store(self) -> None:
        identity = self.db.stat().st_dev, self.db.stat().st_ino
        path = cutover.prepare_store(self.ctx, self.record)
        self.assertEqual(path, self.db)
        self.assertEqual(version(self.db), store_schema.SCHEMA_VERSION)
        after = self.db.stat().st_dev, self.db.stat().st_ino
        self.assertEqual(after, identity)
        self.assertEqual(version(self.ctx.data / SNAPSHOT), 4)
        self.assertEqual(self.record["store"]["phase"], "current_prepared")
        uri = self.db.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            count = conn.execute("SELECT count(*) FROM event_row")
            self.assertEqual(count.fetchone()[0], 1)
        with store.writer_lock(self.ctx.data, wait_s=0):
            pass

    def test_a_later_failure_keeps_the_store_and_the_copy(self) -> None:
        cutover.prepare_store(self.ctx, self.record)
        kept = sha(self.ctx.data / SNAPSHOT)
        link = self.ctx.lib / "current"
        linked = link.is_symlink() and link.readlink()
        self.record["upgrade"] = True
        self.record["failed"] = {"step": "claude", "error": "Error"}
        problems = rollback.rollback_owned(self.ctx, self.record)
        self.assertTrue(self.record["recovery_required"])
        self.assertTrue(any(SNAPSHOT in line for line in problems))
        self.assertEqual(version(self.db), store_schema.SCHEMA_VERSION)
        self.assertEqual(sha(self.ctx.data / SNAPSHOT), kept)
        self.assertEqual(link.is_symlink() and link.readlink(), linked)
        self.assertFalse(snapshot.undo_store(self.ctx, self.record))
        self.assertEqual(sha(self.ctx.data / SNAPSHOT), kept)
        self.assertEqual(version(self.ctx.data / SNAPSHOT), 4)

    def test_a_failed_copy_keeps_schema_4(self) -> None:
        (self.ctx.data / SNAPSHOT).mkdir()
        before = sha(self.db)
        with self.assertRaises(StepFailedError):
            cutover.prepare_store(self.ctx, self.record)
        self.assertEqual(sha(self.db), before)
        self.assertEqual(version(self.db), 4)
        with store.writer_lock(self.ctx.data, wait_s=0):
            pass


if __name__ == "__main__":
    unittest.main()
