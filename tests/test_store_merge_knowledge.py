"""Knowledge of a different person shows its origin and is no guidance.

Two synthetic stores with the same thread, temp homes and MUNINN_HOME.
"""

from __future__ import annotations

import json
import os
import sqlite3
import unittest
from contextlib import closing
from typing import Any
from unittest import mock

from muninn import hook, store
from tests.test_cli_learning import CliLearningCase

OWNER = "Use Python"


class MergeKnowledgeTests(CliLearningCase):
    """The colleague and the owner each have one knowledge entry."""

    def setUp(self) -> None:
        super().setUp()
        code, receipt = self.propose()
        self.assertEqual(code, 0, receipt)
        self.mine = receipt["applied"][0]["knowledge_id"]
        owner = CliLearningCase()
        owner.setUp()
        self.addCleanup(owner.doCleanups)
        code, receipt = owner.propose()
        self.assertEqual(code, 0, receipt)
        theirs = receipt["applied"][0]["knowledge_id"]
        self.bundle = self.tmp / "bundle"
        code, out = owner.call("export", "--to", str(self.bundle))
        self.assertEqual(code, 0, out)
        manifest = json.loads((self.bundle / "manifest.json").read_text())
        self.origin = manifest["store_id"][:12]
        self.theirs = f"{theirs}@{self.origin}"
        self.evidence_ref = (
            f"{self.evidence[0].provider}:{self.evidence[0].thread_id}:"
            f"{self.evidence[0].line}.{self.evidence[0].part}"
        )

    def merge(self) -> dict[str, Any]:
        """Merge the bundle of the owner and require exit 0.

        Returns:
            The merge answer.
        """
        code, out = self.call("import", str(self.bundle), "--merge")
        self.assertEqual(code, 0, out)
        return out

    def listed(self, *argv: str) -> dict[str, str]:
        """Return the knowledge of all projects with its origin.

        Args:
            *argv: More flags.

        Returns:
            Knowledge id to origin.
        """
        code, out = self.call("know", "list", "--all-projects", *argv)
        self.assertEqual(code, 0, out)
        return {item["id"]: item["origin"] for item in out["knowledge"]}

    def start_hook_text(self) -> str:
        """Run the SessionStart hook in the project folder.

        Returns:
            The hook output as JSON text.
        """
        payload = {
            "hook_event_name": "SessionStart",
            "cwd": str(self.cwd),
            "session_id": "s",
            "source": "startup",
        }
        env = {
            "MUNINN_HOME": str(self.home),
            "HOME": str(self.tmp / "userhome"),
        }
        with mock.patch.dict(os.environ, env):
            return json.dumps(hook.session_start(payload, "claude", env))

    def notes(self) -> list[str]:
        """Return the knowledge ids of ``know context``.

        Returns:
            The ids of the notes.
        """
        code, out = self.call("know", "context")
        self.assertEqual(code, 0, out)
        return [note["id"] for note in out["notes"]]

    def test_know_list_shows_both_with_origin(self) -> None:
        self.assertEqual(self.listed(), {self.mine: "local"})
        out = self.merge()
        self.assertEqual(out["added"]["knowledge"], 1)
        both = {self.mine: "local", self.theirs: self.origin}
        self.assertEqual(self.listed(), both)
        only = self.listed("--origin", self.origin)
        self.assertEqual(only, {self.theirs: self.origin})

    def test_know_show_and_search_name_the_origin(self) -> None:
        self.merge()
        code, shown = self.call("know", "show", self.theirs)
        self.assertEqual(code, 0, shown)
        self.assertEqual(shown["origin"], self.origin)
        code, found = self.call("know", "search", "Python", "--all-projects")
        self.assertEqual(code, 0, found)
        origins = {item["origin"] for item in found["knowledge"]}
        self.assertEqual(origins, {"local", self.origin})

    def test_the_same_thread_on_both_sides_stays_twice(self) -> None:
        self.merge()
        code, mine = self.call("open", self.evidence_ref)
        self.assertEqual((code, mine["origin"]), (0, "local"))
        ref = f"{self.evidence_ref}@{self.origin}"
        code, theirs = self.call("open", ref)
        self.assertEqual((code, theirs["origin"]), (0, self.origin))
        self.assertEqual(theirs["text"], mine["text"])
        uri = store.db_path(self.home).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            sources = conn.execute(
                "SELECT count(*) FROM source WHERE thread_id=?",
                (self.evidence[0].thread_id,),
            ).fetchone()[0]
            texts = conn.execute(
                "SELECT count(*) FROM event_text WHERE text=?",
                (mine["text"],),
            ).fetchone()[0]
        self.assertEqual((sources, texts), (2, 1))

    def test_start_hook_shows_no_imported_knowledge(self) -> None:
        before = self.start_hook_text()
        self.assertIn(OWNER, before)
        notes = self.notes()
        self.assertIn(self.mine, notes)
        self.merge()
        after = self.start_hook_text()
        self.assertEqual(after.count(OWNER), before.count(OWNER))
        self.assertNotIn(self.origin, after)
        self.assertEqual(self.notes(), notes)

    def test_erase_by_origin_removes_imported_knowledge(self) -> None:
        self.merge()
        code, out = self.call("erase", "--origin", self.origin, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.listed(), {self.mine: "local"})


if __name__ == "__main__":
    unittest.main()
