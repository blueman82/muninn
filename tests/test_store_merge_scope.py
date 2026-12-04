"""The merge maps the scopes of the bundle to local scopes.

Synthetic Codex rollouts, temp homes and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import unittest

from tests.classify_support import codex_meta, reply, user_msg
from tests.ingest_support import rollout
from tests.store_merge_support import MINE, MINE_WORD, MergeCase, git_repo
from tests.store_move_support import LATER, LATER_WORD, WORD


class MergeScopeTests(MergeCase):
    """A repository of the owner joins the same local repository."""

    def test_the_same_path_under_home_shares_a_scope(self) -> None:
        self.merged()
        self.assertTrue(self.hits(MINE_WORD))
        theirs = self.hits(WORD)
        self.assertTrue(theirs)
        self.assertEqual({hit["origin"] for hit in theirs}, {self.origin()})

    def test_a_folder_with_no_match_keeps_its_own_scope(self) -> None:
        self.export()
        self.computer_b()
        self.repo = self.repo.parent / "other"
        (self.repo / ".git").mkdir(parents=True)
        self.write(rollout(MINE), self.mine_records())
        self.ok("ingest")
        self.merge()
        self.assertTrue(self.hits(MINE_WORD))
        self.assertEqual(self.hits(WORD), [])
        self.assertEqual(self.origins_of(WORD), {self.origin()})

    def test_the_same_git_remote_shares_a_scope(self) -> None:
        team = self.tmp / "homeA" / "team"
        git_repo(team, "https://example.invalid/acme/team.git")
        self.repo = team
        records = [
            codex_meta("user", LATER, cwd=str(team)),
            user_msg(1, f"team {LATER_WORD}"),
            reply(2, "team reply"),
        ]
        self.write(rollout(LATER), records)
        self.ok("ingest")
        self.export()
        self.computer_b()
        self.repo = self.repo.parent / "code" / "mine"
        git_repo(self.repo, "https://example.invalid/acme/team")
        self.write(rollout(MINE), self.mine_records())
        self.ok("ingest")
        self.assertTrue(self.hits(MINE_WORD))
        out = self.merge()
        self.assertGreater(out["scopes"]["mapped"], 0)
        theirs = self.hits(LATER_WORD)
        self.assertTrue(theirs)
        self.assertEqual({hit["origin"] for hit in theirs}, {self.origin()})


if __name__ == "__main__":
    unittest.main()
