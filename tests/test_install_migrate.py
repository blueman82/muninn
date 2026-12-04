"""An upgrade refuses a schema 2 or schema 3 store and leaves it unchanged.

Installer fakes only: a temp HOME, fake launchd and a temp git repo.
"""

from __future__ import annotations

import unittest
from pathlib import Path

from install import failure_text
from install import installer as co
from muninn import store
from tests.test_install_snapshot import SnapshotCase
from tests.test_store_old_schema import DETAIL, old_store


class OldStoreUpgradeTests(SnapshotCase):
    """The installer tells the step and makes no copy of an old store."""

    def kept_copies(self) -> list[str]:
        """Name the pre-upgrade copies in the data folder.

        Returns:
            The sorted file names.
        """
        return sorted(
            p.name
            for p in self.data.iterdir()
            if p.name.startswith(store.PRE_UPGRADE_PREFIX)
        )

    def refuse(self, version: int) -> None:
        """Upgrade over an old store and require the refusal.

        Args:
            version: The old schema version of the store.
        """
        self.store.unlink()
        old_store(self.store, version)
        before = self.store.read_bytes()
        with self.assertRaises(co.StepFailedError) as caught:
            co.install(self.ctx, self.w.repo, self.sha2)
        self.assertEqual(str(caught.exception), DETAIL)
        self.assertEqual(self.store.read_bytes(), before)
        self.assertEqual(self.kept_copies(), [])
        self.assertEqual(self.selection(), Path(self.first))
        self.assertIsNone(self.w.fake.loaded)

    def test_upgrade_refuses_a_schema_2_store_with_the_step(self) -> None:
        self.refuse(2)

    def test_upgrade_refuses_a_schema_3_store_with_the_step(self) -> None:
        self.refuse(3)

    def test_the_step_detail_gets_the_store_explanation(self) -> None:
        text = failure_text.explain(DETAIL)
        self.assertEqual(text, failure_text.explain("cutover_required"))
        self.assertNotEqual(text, failure_text.explain("no_such_code"))

    def test_current_store_upgrade_makes_no_copy(self) -> None:
        co.install(self.ctx, self.w.repo, self.sha2)
        self.assertEqual(self.kept_copies(), [])
        self.assertEqual(self.record()["outcome"], "ok")


if __name__ == "__main__":
    unittest.main()
