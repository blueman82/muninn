"""Computer A with a full store, and a clean computer B for a move.

Synthetic Codex rollouts, temp homes and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from muninn import store
from tests.classify_support import (
    EXEC_ARGS,
    codex_meta,
    fc_output,
    function_call,
    reply,
    user_msg,
)
from tests.cli_support import CliCase
from tests.ingest_support import Record, rollout

KEEP = "0199cccc-0000-4000-8000-000000000001"
GONE = "0199cccc-0000-4000-8000-000000000002"
LATER = "0199cccc-0000-4000-8000-000000000003"
WORD = "quillmarsh"
TOOL_WORD = "fernquartz"
GONE_WORD = "zebrafence"
LATER_WORD = "otterplank"
SCRUB_WORD = "tokenwillow"
REF = f"codex:{KEEP}:3.1"
ROOTS = ("codex-sessions", "codex-archived", "claude-projects")
GIT_NAME = "Ada Example"


def sha(path: Path) -> str:
    """Hash a file.

    Args:
        path: The file.

    Returns:
        The hex SHA-256 of the file bytes.
    """
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rows(home: Path, sql: str) -> list[tuple[Any, ...]]:
    """Read rows from the store of a data home.

    Args:
        home: The data home.
        sql: One SELECT statement.

    Returns:
        The rows as tuples.
    """
    uri = store.db_path(home).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        return [tuple(row) for row in conn.execute(sql)]


def table_counts(home: Path) -> dict[str, int]:
    """Count the rows of each plain table of a store.

    Args:
        home: The data home.

    Returns:
        Table name to row count.
    """
    names = rows(
        home,
        "SELECT name FROM sqlite_schema WHERE type = 'table'"
        " AND name NOT LIKE 'sqlite_%'"
        " AND sql NOT LIKE 'CREATE VIRTUAL%' ORDER BY name",
    )
    return {
        row[0]: rows(home, f'SELECT count(*) FROM "{row[0]}"')[0][0]
        for row in names
    }


class MoveCase(CliCase):
    """Computer A holds events, tool output, erase and scrub records."""

    def setUp(self) -> None:
        super().setUp()
        self.conn.close()
        self.home_a = self.home
        self.roots_a = dict(self.roots)
        self.repo = self.tmp / "homeA" / "proj"
        (self.repo / ".git").mkdir(parents=True)
        self.env["HOME"] = str(self.tmp / "homeA")
        # A fixed git name keeps the default export label the same on
        # each computer.
        gitconfig = self.tmp / "gitconfig"
        gitconfig.write_text(f"[user]\n\tname = {GIT_NAME}\n")
        self.env["GIT_CONFIG_GLOBAL"] = str(gitconfig)
        self.bundle = self.tmp / "bundle"
        self.write(rollout(KEEP), self.keep_records())
        self.write(rollout(GONE), self.gone_records())
        self.ok("ingest")
        self.assertTrue(self.hits(GONE_WORD, "--all-projects"))
        self.ok("erase", "--match", GONE_WORD, "--yes")
        self.assertEqual(self.hits(GONE_WORD, "--all-projects"), [])
        self.ok("scrub", SCRUB_WORD, "--yes")

    def keep_records(self) -> list[Record]:
        """Return a session with a prompt, a reply and tool output.

        Returns:
            The records of the session.
        """
        return [
            codex_meta("user", KEEP, cwd=str(self.repo)),
            user_msg(1, f"check the notes {SCRUB_WORD}"),
            reply(2, f"the notes name {WORD}"),
            function_call(3, "exec_command", EXEC_ARGS, "c1"),
            fc_output(4, "c1", f"notes: {TOOL_WORD}\n"),
        ]

    def gone_records(self) -> list[Record]:
        """Return a session that the owner erases on computer A.

        Returns:
            The records of the session.
        """
        return [
            codex_meta("user", GONE, cwd=str(self.repo)),
            user_msg(1, f"remember {GONE_WORD} please"),
            reply(2, "noted"),
        ]

    def ok(self, *argv: str) -> dict[str, Any]:
        """Run one muninn command and require exit 0.

        Args:
            *argv: The command line after ``muninn``.

        Returns:
            The JSON answer.
        """
        code, out, _ = self.muninn(*argv)
        self.assertEqual(code, 0, out)
        return out

    def hits(self, word: str, *argv: str) -> list[dict[str, Any]]:
        """Search from the current project folder.

        Args:
            word: The query.
            *argv: More flags.

        Returns:
            The prompt and reply hits.
        """
        return self.ok("search", word, *argv)["hits"]

    def export(self) -> dict[str, Any]:
        """Export the store of computer A into the bundle folder.

        Returns:
            The export answer.
        """
        return self.ok("export", "--to", str(self.bundle))

    def computer_b(self, name: str = "B") -> None:
        """Point HOME, MUNINN_HOME and the roots at a clean computer B.

        Args:
            name: A name that keeps each computer B apart.
        """
        self.home = self.tmp / name
        base = self.tmp / f"{name}-roots"
        self.roots = {key: base / key for key in ROOTS}
        for path in self.roots.values():
            path.mkdir(parents=True)
        user = self.tmp / f"{name}-user"
        self.repo = user / "proj"
        (self.repo / ".git").mkdir(parents=True)
        roots = {key: str(path) for key, path in self.roots.items()}
        self.env |= {
            "HOME": str(user),
            "MUNINN_HOME": str(self.home),
            "MUNINN_ROOTS": json.dumps(roots),
        }

    def fresh_install(self, name: str = "B") -> None:
        """Make computer B with the empty store of a fresh install.

        Args:
            name: A name that keeps each computer B apart.
        """
        self.computer_b(name)
        self.ok("ingest")
        self.assertTrue(store.db_path(self.home).exists())

    def moved(self) -> dict[str, Any]:
        """Export on computer A, then import on a clean computer B.

        Returns:
            The import answer.
        """
        self.export()
        self.fresh_install()
        return self.ok("import", str(self.bundle))
