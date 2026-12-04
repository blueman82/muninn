"""Erase the data of one origin by its label, and limit selectors to it.

Synthetic Codex rollouts, temp homes and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import unittest

from muninn import store
from tests.classify_support import codex_meta, reply, user_msg
from tests.ingest_support import rollout
from tests.store_merge_support import MINE_WORD, MergeCase
from tests.store_move_support import GONE, KEEP, REF, WORD, rows, sha

LABEL = "Ana Example"
SHARED = "0199dddd-0000-4000-8000-000000000003"
THIRD = "0199ffff-0000-4000-8000-000000000001"


class OriginLabelTests(MergeCase):
    """A colleague merged the bundle of computer A with a label."""

    def labelled(self) -> str:
        """Export A with the label, then merge it on computer B.

        Returns:
            The origin id of A.
        """
        self.ok("export", "--to", str(self.bundle), "--label", LABEL)
        self.colleague()
        return self.merge()["origin"]

    def shared_session(self) -> None:
        """Add a local session whose prompt holds the word of A."""
        records = [
            codex_meta("user", SHARED, cwd=str(self.repo)),
            user_msg(1, f"local copy {WORD}"),
            reply(2, "local reply"),
        ]
        self.write(rollout(SHARED), records)
        self.ok("ingest")

    def imported_sessions(self, origin: str) -> set[str]:
        """Return the ids of the sessions of one origin that have events.

        Args:
            origin: The origin id.

        Returns:
            The distinct session roots of that origin.
        """
        sql = (
            "SELECT DISTINCT s.session_root FROM source s"
            " JOIN event_row e ON e.source_id = s.id"
            f" WHERE s.origin = '{origin}'"
        )
        return {row[0] for row in rows(self.home, sql)}

    def test_erase_by_label_removes_the_origin(self) -> None:
        self.labelled()
        dry = self.ok("erase", "--origin", LABEL)
        self.assertIs(dry["dry_run"], True)
        self.assertGreater(dry["events"], 0)
        self.assertTrue(self.hits(WORD, "--all-projects"))
        out = self.ok("erase", "--origin", LABEL, "--yes")
        self.assertEqual(out["events"], dry["events"])
        self.assertEqual(self.hits(WORD, "--all-projects"), [])
        self.assertTrue(self.hits(MINE_WORD))
        listed = self.ok("origins")["origins"]
        self.assertEqual([item["origin"] for item in listed], ["local"])

    def test_a_label_of_two_origins_is_refused(self) -> None:
        self.ok("export", "--to", str(self.bundle), "--label", "Ana")
        self.computer_b("C")
        records = [
            codex_meta("user", THIRD, cwd=str(self.repo)),
            user_msg(1, "third person prompt"),
            reply(2, "third person reply"),
        ]
        self.write(rollout(THIRD), records)
        self.ok("ingest")
        second = self.tmp / "second"
        self.ok("export", "--to", str(second), "--label", "Ana")
        self.colleague()
        self.merge()
        self.merge(bundle=second)
        code, out, _ = self.muninn("erase", "--origin", "Ana", "--yes")
        self.assertEqual((code, out["error"]), (2, "origin_ambiguous"))
        self.assertTrue(self.hits(WORD, "--all-projects"))
        self.ok("erase", "--origin", self.origin(), "--yes")
        self.assertEqual(self.hits(WORD, "--all-projects"), [])

    def test_match_with_origin_keeps_other_origins(self) -> None:
        origin = self.labelled()
        self.shared_session()
        self.assertEqual(self.origins_of(WORD), {"local", origin})
        self.ok("erase", "--match", WORD, "--origin", LABEL, "--yes")
        self.assertEqual(self.origins_of(WORD), {"local"})
        self.ok("erase", "--match", WORD, "--origin", "local", "--yes")
        self.assertEqual(self.origins_of(WORD), set())

    def test_match_with_local_origin_keeps_imported_data(self) -> None:
        origin = self.labelled()
        self.shared_session()
        self.ok("erase", "--match", WORD, "--origin", "local", "--yes")
        self.assertEqual(self.origins_of(WORD), {origin})

    def test_session_with_origin_names_imported_data(self) -> None:
        origin = self.labelled()
        ref = f"{REF}@{origin}"
        self.ok("open", ref)
        self.ok("erase", "--session", KEEP, "--origin", LABEL, "--yes")
        code, _, _ = self.muninn("open", ref)
        self.assertNotEqual(code, 0)
        self.assertTrue(self.hits(MINE_WORD))

    def test_an_origin_end_that_differs_is_refused(self) -> None:
        origin = self.labelled()
        before = sha(store.db_path(self.home))
        code, out, _ = self.muninn(
            "erase", "--session", f"{KEEP}@{origin}", "--origin", "local"
        )
        self.assertEqual((code, out["error"]), (2, "origin_mismatch"))
        self.assertEqual(sha(store.db_path(self.home)), before)
        self.ok("open", f"{REF}@{origin}")

    def test_keep_with_origin_removes_the_other_sessions(self) -> None:
        origin = self.labelled()
        self.assertEqual(self.imported_sessions(origin), {KEEP, GONE})
        keep = ("--origin", LABEL, "--keep-session", KEEP)
        dry = self.ok("erase", *keep)
        self.assertIs(dry["dry_run"], True)
        self.assertEqual(self.imported_sessions(origin), {KEEP, GONE})
        self.ok("erase", *keep, "--yes")
        self.assertEqual(self.imported_sessions(origin), {KEEP})
        self.assertTrue(self.hits(MINE_WORD))
        self.merge()
        self.assertEqual(self.imported_sessions(origin), {KEEP})

    def test_keep_needs_a_bundle_or_an_origin(self) -> None:
        self.labelled()
        before = sha(store.db_path(self.home))
        code, out, _ = self.muninn("erase", "--keep-session", KEEP, "--yes")
        self.assertEqual(
            (code, out["error"]), (2, "keep_needs_bundle_or_origin")
        )
        self.assertEqual(sha(store.db_path(self.home)), before)

    def test_origin_in_a_bundle(self) -> None:
        origin = self.labelled()
        from_b = self.tmp / "from-b"
        self.ok("export", "--to", str(from_b))
        live = sha(store.db_path(self.home))
        theirs = f"SELECT count(*) FROM source WHERE origin = '{origin}'"
        mine = "SELECT count(*) FROM source WHERE origin = 'local'"
        self.assertGreater(rows(from_b, theirs)[0][0], 0)
        journal = from_b / "tombstones.jsonl"
        self.assertIn(origin, journal.read_text())
        out = self.ok(
            "erase", "--bundle", str(from_b), "--origin", LABEL, "--yes"
        )
        self.assertEqual(out["mode"], "origin")
        self.assertEqual(rows(from_b, theirs), [(0,)])
        self.assertGreater(rows(from_b, mine)[0][0], 0)
        if journal.exists():
            self.assertNotIn(origin, journal.read_text())
        self.assertEqual(sha(store.db_path(self.home)), live)
        self.computer_b("D")
        self.ok("ingest")
        self.ok("import", str(from_b), "--merge")
        self.assertTrue(self.hits(MINE_WORD, "--all-projects"))
        self.assertEqual(self.hits(WORD, "--all-projects"), [])


if __name__ == "__main__":
    unittest.main()
