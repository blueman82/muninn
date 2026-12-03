"""The installer copies a schema-2 store before it migrates it.

Installer fakes only: a temp HOME, fake launchd and a temp git repo.
"""

from __future__ import annotations

import unittest
from contextlib import closing

from install import installer as co
from muninn import store
from tests.store_support import assert_private
from tests.store_v2_support import (
    add_v2_event,
    add_v2_scope,
    add_v2_source,
    make_v2_store,
    open_raw,
)
from tests.test_install_snapshot import SnapshotCase

OLD = "an old prompt from before the upgrade"


class MigrateUpgradeTests(SnapshotCase):
    """An upgrade keeps a private copy of the schema-2 store."""

    def old_store(self) -> int:
        """Replace the live store with a schema-2 store and one event.

        Returns:
            The event id.
        """
        self.store.unlink()
        make_v2_store(self.store)
        with closing(open_raw(self.store)) as conn:
            scope = add_v2_scope(conn)
            source = add_v2_source(conn, "thr-old", status="missing")
            return add_v2_event(conn, source, scope, 2, OLD)

    def test_upgrade_copies_a_schema_2_store_then_migrates_it(self) -> None:
        event = self.old_store()
        co.install(self.ctx, self.w.repo, self.sha2)
        assert_private(self, self.snap)
        with closing(open_raw(self.snap)) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            kept = conn.execute(
                "SELECT text FROM event WHERE id = ?", (event,)
            ).fetchone()[0]
        self.assertEqual((version, kept), (2, OLD))
        with closing(store.connect_ro(self.store)) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            text = conn.execute(
                "SELECT text FROM event WHERE id = ?", (event,)
            ).fetchone()[0]
        self.assertEqual((version, text), (store.SCHEMA_VERSION, OLD))
        self.assertEqual(self.record()["outcome"], "ok")
        self.assertEqual(self.record()["snapshot"]["name"], self.snap.name)

    def test_upgrade_refuses_when_the_copy_name_is_taken(self) -> None:
        self.old_store()
        self.snap.write_bytes(b"an older private copy")
        self.snap.chmod(0o600)
        before = self.store.read_bytes()
        with self.assertRaisesRegex(co.StepFailedError, "snapshot_exists"):
            co.install(self.ctx, self.w.repo, self.sha2)
        self.assertEqual(self.store.read_bytes(), before)
        self.assertEqual(self.snap.read_bytes(), b"an older private copy")

    def test_current_store_upgrade_makes_no_copy(self) -> None:
        co.install(self.ctx, self.w.repo, self.sha2)
        self.assertFalse(self.snap.exists())
        self.assertEqual(self.record()["outcome"], "ok")


if __name__ == "__main__":
    unittest.main()
