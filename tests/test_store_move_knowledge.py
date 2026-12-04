"""Knowledge stays current when the computer has no transcript.

Synthetic Codex rollouts, temp homes and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest import mock

from muninn import cli, hook, store
from tests.test_cli_learning import CliLearningCase

ROOTS = ("codex-sessions", "codex-archived", "claude-projects")
OWNER = "Use Python for this project"


class KnowledgeMoveTests(CliLearningCase):
    """know list and know show find moved knowledge, and erase removes it."""

    def setUp(self) -> None:
        super().setUp()
        self.user = self.tmp / "userA"
        old = self.cwd
        self.cwd = self.user / "project"
        self.cwd.mkdir(parents=True)
        self.conn.execute(
            "INSERT INTO scope_path(cwd,scope_id,method)"
            " SELECT ?,scope_id,'cwd' FROM scope_path WHERE cwd=?",
            (str(self.cwd), str(old)),
        )
        code, receipt = self.propose()
        self.assertEqual(code, 0, receipt)
        self.ident = receipt["applied"][0]["knowledge_id"]
        self.assertEqual(self.listed(), [self.ident])

    def call(self, *argv: str) -> tuple[int, dict[str, Any]]:
        """Run the real CLI with the current user home and cwd.

        Args:
            *argv: The command line after ``muninn``.

        Returns:
            The exit code and the JSON answer.
        """
        output, errors = io.StringIO(), io.StringIO()
        previous = Path.cwd()
        env = {"MUNINN_HOME": str(self.home), "HOME": str(self.user)}
        with (
            mock.patch.dict(os.environ, env),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(errors),
        ):
            os.chdir(self.cwd)
            try:
                code = cli.main(argv)
            finally:
                os.chdir(previous)
        raw = output.getvalue()
        self.last_stdout = raw
        self.last_stderr = errors.getvalue()
        return code, json.loads(raw) if raw else {}

    def listed(self) -> list[str]:
        """Return the knowledge ids that ``know list`` shows.

        Returns:
            The ids, newest first.
        """
        code, out = self.call("know", "list")
        self.assertEqual(code, 0, out)
        return [item["id"] for item in out["knowledge"]]

    def statuses(self) -> set[str]:
        """Return the source statuses of the current store.

        Returns:
            Each status that a source row has.
        """
        uri = store.db_path(self.home).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            found = conn.execute("SELECT status FROM source")
            return {row[0] for row in found}

    def move(self) -> None:
        """Export, then import under a new home with empty roots."""
        bundle = self.tmp / "bundle"
        code, out = self.call("export", "--to", str(bundle))
        self.assertEqual(code, 0, out)
        self.home = self.tmp / "B"
        self.user = self.tmp / "userB"
        self.cwd = self.user / "project"
        self.cwd.mkdir(parents=True)
        roots = {key: self.tmp / "B-roots" / key for key in ROOTS}
        for path in roots.values():
            path.mkdir(parents=True)
        value = json.dumps({key: str(path) for key, path in roots.items()})
        patch = mock.patch.dict(os.environ, {"MUNINN_ROOTS": value})
        patch.start()
        self.addCleanup(patch.stop)
        code, out = self.call("import", str(bundle))
        self.assertEqual(code, 0, out)
        self.assertEqual(out["counts"]["knowledge"], 1)
        self.assertGreaterEqual(out["aliases"], 1)
        code, out = self.call("ingest")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.statuses(), {"missing"})

    def test_deleted_transcript_keeps_knowledge(self) -> None:
        self.path.unlink()
        code, out = self.call("ingest")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.statuses(), {"missing"})
        self.assertEqual(self.listed(), [self.ident])

    def test_moved_knowledge_stays_current(self) -> None:
        self.move()
        self.assertEqual(self.listed(), [self.ident])
        code, shown = self.call("know", "show", self.ident)
        self.assertEqual(code, 0, shown)
        self.assertEqual(shown["id"], self.ident)
        code, context = self.call("know", "context")
        self.assertEqual(code, 0, context)
        self.assertIn(self.ident, [note["id"] for note in context["notes"]])

    def test_start_hook_shows_moved_knowledge(self) -> None:
        self.move()
        payload = {
            "hook_event_name": "SessionStart",
            "cwd": str(self.cwd),
            "session_id": "s",
            "source": "startup",
        }
        env = {"MUNINN_HOME": str(self.home), "HOME": str(self.user)}
        with mock.patch.dict(os.environ, env):
            start = hook.session_start(payload, "claude", env)
        self.assertIn("Use Python", json.dumps(start))

    def test_moved_knowledge_can_be_erased(self) -> None:
        self.move()
        code, out = self.call("erase", "--match", OWNER, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.listed(), [])


if __name__ == "__main__":
    unittest.main()
