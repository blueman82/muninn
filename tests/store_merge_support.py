"""A colleague on computer B merges the bundle of the owner on computer A.

Synthetic Codex rollouts, temp homes and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from typing import Any

from muninn import store_schema, store_text
from tests.classify_support import codex_meta, reply, user_msg
from tests.ingest_support import Record, rollout
from tests.store_move_support import MoveCase, rows, sha

MINE = "0199dddd-0000-4000-8000-000000000001"
MINE_WORD = "lindenbrook"
OLD_THREAD = "0199eeee-0000-4000-8000-000000000001"
OLD_WORD = "copperheron"
OLD_HOME = "/Users/olduser"
OLD_CWD = OLD_HOME + "/proj"
TABLES = (
    "event_row",
    "event_text",
    "raw_line",
    "source_line",
    "source",
    "tombstone",
    "scrub_record",
    "knowledge",
)


def merge_tables(home: Path) -> dict[str, int]:
    """Count the rows of the tables that a merge or an erase changes.

    Args:
        home: The data home.

    Returns:
        Table name to row count.
    """
    return {
        name: rows(home, f"SELECT count(*) FROM {name}")[0][0]
        for name in TABLES
    }


def journal(home: Path) -> bytes:
    """Return the bytes of the tombstone journal.

    Args:
        home: The data home.

    Returns:
        The bytes, or empty bytes when the journal does not exist.
    """
    path = home / "tombstones.jsonl"
    return path.read_bytes() if path.exists() else b""


def schema4_store(path: Path, word: str) -> None:
    """Write a schema 4 store with one prompt, as an older release made it.

    Args:
        path: The new database file.
        word: A word of the prompt.
    """
    text = f"old prompt {word}"
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        store_schema.execute_script(conn, store_schema.SCHEMA_V4_SQL)
        conn.execute("PRAGMA user_version=4")
        conn.execute(
            "INSERT INTO scope(id, key, label, kind)"
            " VALUES (1, ?, 'proj', 'dir')",
            (OLD_CWD,),
        )
        conn.execute(
            "INSERT INTO source(id, provider, thread_id, session_root,"
            " thread_class, class_reason, replay_mode, root, path,"
            " first_line_sha256, ino, size, mtime_ns, status,"
            " classifier_version, first_seen, last_seen)"
            " VALUES (1, 'codex', ?, ?, 'primary', 'thread_source=user',"
            " 'none', 'codex-sessions', 'old/rollout.jsonl', ?, 1, 1, 1,"
            " 'missing', 1, 0, 0)",
            (OLD_THREAD, OLD_THREAD, "0" * 64),
        )
        conn.execute(
            "INSERT INTO event_text(id, key, text) VALUES (1, ?, ?)",
            (store_text.text_key(text), text),
        )
        conn.execute(
            "INSERT INTO event_row(source_id, line, part, byte_offset,"
            " line_sha256, seq, ts, role, kind, scope_id, cwd, text_id)"
            " VALUES (1, 2, 1, 0, ?, 2, '2026-11-01T00:00:00Z', 'user',"
            " 'prompt', 1, ?, 1)",
            (hashlib.sha256(text.encode()).hexdigest(), OLD_CWD),
        )
    path.chmod(0o600)


def fix_manifest(bundle: Path) -> None:
    """Write the SHA-256 of a changed bundle store into its manifest.

    Args:
        bundle: The bundle folder.
    """
    path = bundle / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["files"]["muninn.sqlite"] = sha(bundle / "muninn.sqlite")
    path.write_text(json.dumps(manifest))


def old_bundle(folder: Path, word: str = OLD_WORD) -> None:
    """Write the bundle of an older release with a schema 4 store.

    Args:
        folder: The new bundle folder.
        word: A word of the one prompt.
    """
    folder.mkdir(mode=0o700)
    schema4_store(folder / "muninn.sqlite", word)
    manifest = {"format": "muninn-export", "home": OLD_HOME, "files": {}}
    (folder / "manifest.json").write_text(json.dumps(manifest))
    fix_manifest(folder)


def git_repo(path: Path, url: str) -> None:
    """Make a real Git repository with the remote ``origin``.

    Args:
        path: The new repository folder.
        url: The URL of the remote.
    """
    path.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {"HOME": str(path.parent), "GIT_CONFIG_NOSYSTEM": "1"}
    for argv in (
        ["git", "init", "-q", str(path)],
        ["git", "-C", str(path), "remote", "add", "origin", url],
    ):
        subprocess.run(argv, check=True, env=env, capture_output=True)


def store_id(bundle: Path) -> str:
    """Return the store id in the manifest of a bundle.

    Args:
        bundle: The bundle folder.

    Returns:
        The store id.
    """
    manifest = json.loads((bundle / "manifest.json").read_text())
    return manifest["store_id"]


class MergeCase(MoveCase):
    """Computer A is the owner. Computer B is a colleague with a store."""

    def setUp(self) -> None:
        super().setUp()
        self.env_a = dict(self.env)
        self.repo_a = self.repo
        self.b_home = self.home
        self.b_roots = dict(self.roots)
        self.b_repo = self.repo
        self.b_env = dict(self.env)

    def computer_a(self) -> None:
        """Point HOME, MUNINN_HOME and the roots at computer A again."""
        self.home = self.home_a
        self.roots = dict(self.roots_a)
        self.repo = self.repo_a
        self.env = dict(self.env_a)

    def mine_records(self) -> list[Record]:
        """Return one session of the colleague in the current repo.

        Returns:
            The records of the session.
        """
        return [
            codex_meta("user", MINE, cwd=str(self.repo)),
            user_msg(1, f"my own {MINE_WORD}"),
            reply(2, "my own reply"),
        ]

    def colleague(self, name: str = "B") -> None:
        """Make computer B with one session of the colleague.

        Args:
            name: A name that keeps each computer apart.
        """
        self.computer_b(name)
        self.write(rollout(MINE), self.mine_records())
        self.ok("ingest")
        self.b_home = self.home
        self.b_roots = dict(self.roots)
        self.b_repo = self.repo
        self.b_env = dict(self.env)

    def colleague_again(self) -> None:
        """Point HOME, MUNINN_HOME and the roots at computer B again."""
        self.home = self.b_home
        self.roots = dict(self.b_roots)
        self.repo = self.b_repo
        self.env = dict(self.b_env)

    def merge(self, *argv: str, bundle: Path | None = None) -> dict[str, Any]:
        """Merge a bundle into the current store and require exit 0.

        Args:
            *argv: More flags.
            bundle: The bundle folder, by default the bundle of A.

        Returns:
            The merge answer.
        """
        folder = bundle or self.bundle
        return self.ok("import", str(folder), "--merge", *argv)

    def origin(self, bundle: Path | None = None) -> str:
        """Return the origin id of a bundle.

        Args:
            bundle: The bundle folder, by default the bundle of A.

        Returns:
            The first 12 characters of the store id.
        """
        return store_id(bundle or self.bundle)[:12]

    def merged(self) -> dict[str, Any]:
        """Export on computer A, then merge on a colleague computer B.

        Returns:
            The merge answer.
        """
        self.export()
        self.colleague()
        return self.merge()

    def origins_of(self, word: str) -> set[str]:
        """Return the origins of the hits of a search in all projects.

        Args:
            word: The query.

        Returns:
            The origin of each prompt and reply hit.
        """
        return {hit["origin"] for hit in self.hits(word, "--all-projects")}
