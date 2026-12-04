"""Learning, doctor and a chain of merges over three computers.

Synthetic Codex rollouts, temp homes and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import unittest
from unittest import mock

from muninn import cli
from tests.cli_support import fake_run
from tests.store_merge_support import MINE, MINE_WORD, MergeCase
from tests.store_move_support import GIT_NAME, KEEP, WORD, rows

STORE_CHECKS = (
    "data_dir_mode",
    "file_modes",
    "unexpected_files",
    "unowned_journal",
    "store_readable",
    "quick_check",
)


class MergeMoreTests(MergeCase):
    """Imported events stay out of learning, and origins pass along."""

    def test_learning_uses_only_local_sessions(self) -> None:
        self.merged()
        self.ok("learn", "on")
        self.ok("ingest")
        session = f"{KEEP}@{self.origin()}"
        code, out, _ = self.muninn("learn", "request", "--session", session)
        self.assertEqual((code, out["error"]), (2, "source_not_local"))
        _, out, _ = self.muninn("learn", "request", "--session", MINE)
        self.assertNotEqual(out.get("error"), "source_not_local")
        found = rows(
            self.home,
            f"SELECT count(*) FROM review_request WHERE thread_id='{KEEP}'",
        )
        self.assertEqual(found, [(0,)])

    def test_doctor_accepts_the_merged_home(self) -> None:
        self.merged()
        with mock.patch.object(cli.obs, "run", fake_run()):
            _, out, _ = self.muninn("doctor")
        checks = {check["check"]: check["ok"] for check in out["checks"]}
        for name in STORE_CHECKS:
            self.assertIs(checks[name], True, name)

    def test_own_data_in_a_bundle_is_skipped(self) -> None:
        self.merged()
        from_b = self.tmp / "from-b"
        self.ok("export", "--to", str(from_b))
        self.computer_a()
        mine = self.hits(WORD, "--all-projects")
        self.assertTrue(mine)
        out = self.merge(bundle=from_b)
        self.assertEqual(out["origin"], self.origin(from_b))
        self.assertEqual(self.hits(WORD, "--all-projects"), mine)
        self.assertEqual(self.origins_of(MINE_WORD), {out["origin"]})
        listed = self.ok("origins")["origins"]
        found = {item["origin"] for item in listed}
        self.assertEqual(found, {"local", out["origin"]})

    def test_a_third_computer_keeps_both_origins(self) -> None:
        self.merged()
        from_b = self.tmp / "from-b"
        self.ok("export", "--to", str(from_b))
        self.computer_b("C")
        self.ok("ingest")
        self.merge(bundle=from_b)
        owner, colleague = self.origin(), self.origin(from_b)
        listed = self.ok("origins")["origins"]
        labels = {item["origin"]: item["label"] for item in listed}
        self.assertEqual(set(labels), {"local", owner, colleague})
        self.assertEqual(labels[owner], GIT_NAME)
        self.assertEqual(self.origins_of(WORD), {owner})
        self.assertEqual(self.origins_of(MINE_WORD), {colleague})


if __name__ == "__main__":
    unittest.main()
