"""Erase in an export bundle, with remove and keep selectors.

Synthetic Codex rollouts, temp homes and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any
from unittest import mock

from muninn import cli_core, store, store_schema
from muninn.store_bundle import read_manifest
from tests.classify_support import codex_meta, reply, user_msg
from tests.ingest_support import rollout
from tests.store_merge_support import OLD_WORD, git_repo, old_bundle
from tests.store_move_support import GONE, KEEP, WORD, MoveCase, rows, sha

OTHER = "0199cccc-0000-4000-8000-000000000004"
OTHER_WORD = "mossgarnet"
NAMES_GONE = (
    f"SELECT count(*) FROM tombstone WHERE session_root = '{GONE}'"
    f" OR thread_id = '{GONE}'"
)
NAMES_OTHER = f"SELECT count(*) FROM tombstone WHERE session_root = '{OTHER}'"


class BundleCase(MoveCase):
    """Computer A has a second project, and a bundle of its store."""

    def setUp(self) -> None:
        super().setUp()
        self.other_repo = self.tmp / "homeA" / "other"
        git_repo(self.other_repo, "https://example.invalid/acme/other.git")
        records = [
            codex_meta("user", OTHER, cwd=str(self.other_repo)),
            user_msg(1, f"look at {OTHER_WORD} first"),
            reply(2, f"done with {OTHER_WORD}"),
        ]
        self.write(rollout(OTHER), records)
        self.ok("ingest")
        self.export()

    def erase_bundle(self, *argv: str) -> tuple[int, Any]:
        """Run ``muninn erase --bundle`` on the bundle of computer A.

        Args:
            *argv: More flags.

        Returns:
            The exit code and the JSON answer.
        """
        code, out, _ = self.muninn(
            "erase", "--bundle", str(self.bundle), *argv
        )
        return code, out

    def hashes(self, folder: Path | None = None) -> dict[str, str]:
        """Hash each file of a bundle folder.

        Args:
            folder: The folder, by default the bundle of A.

        Returns:
            File name to hex SHA-256.
        """
        where = folder or self.bundle
        return {p.name: sha(p) for p in sorted(where.iterdir())}

    def data(self) -> bytes:
        """Return the bytes of all files of the bundle.

        Returns:
            The bytes of each file, one after the other.
        """
        files = sorted(self.bundle.iterdir())
        return b"".join(path.read_bytes() for path in files)

    def count(self, sql: str) -> int:
        """Run one count query on the store of the bundle.

        Args:
            sql: A SELECT that gives one number.

        Returns:
            The number.
        """
        return int(rows(self.bundle, sql)[0][0])

    def sessions(self) -> set[str]:
        """Return the session ids of the bundle store.

        Returns:
            The distinct session roots of the sources.
        """
        sql = "SELECT DISTINCT session_root FROM source"
        return {row[0] for row in rows(self.bundle, sql)}


class EraseBundleTests(BundleCase):
    """The erase changes only the bundle, and only with --yes."""

    def test_dry_run_counts_and_changes_nothing(self) -> None:
        before = self.hashes()
        code, out = self.erase_bundle(
            "--keep-scope", str(self.repo), "--dry-run"
        )
        self.assertEqual(code, 0, out)
        self.assertIs(out["dry_run"], True)
        self.assertEqual(out["mode"], "keep")
        self.assertEqual(out["bundle"], str(self.bundle.absolute()))
        self.assertEqual(out["removed"]["sessions"], 1)
        self.assertGreater(out["removed"]["events"], 0)
        self.assertEqual(self.hashes(), before)

    def test_no_yes_is_a_dry_run(self) -> None:
        before = self.hashes()
        code, out = self.erase_bundle("--keep-session", KEEP)
        self.assertEqual(code, 0, out)
        self.assertIs(out["dry_run"], True)
        self.assertIn("note", out)
        self.assertEqual(self.hashes(), before)

    def test_keep_scope_leaves_only_that_scope(self) -> None:
        events = self.count("SELECT count(*) FROM event_row")
        raw = self.count("SELECT count(*) FROM raw_line")
        self.assertIn(OTHER_WORD.encode(), self.data())
        keep = ("--keep-scope", str(self.repo))
        code, dry = self.erase_bundle(*keep, "--dry-run")
        self.assertEqual(code, 0, dry)
        code, out = self.erase_bundle(*keep, "--yes")
        self.assertEqual(code, 0, out)
        self.assertIs(out["dry_run"], False)
        self.assertEqual(out["removed"], dry["removed"])
        self.assertEqual(out["residue"], 0)
        left = self.count("SELECT count(*) FROM event_row")
        self.assertEqual(left, events - out["removed"]["events"])
        left = self.count("SELECT count(*) FROM raw_line")
        self.assertEqual(left, raw - out["removed"]["raw_lines"])
        self.assertEqual(self.sessions(), {KEEP, GONE})
        self.assertNotIn(OTHER_WORD.encode(), self.data())
        self.assertIn(WORD.encode(), self.data())
        read_manifest(self.bundle)
        mode = (self.bundle / "muninn.sqlite").stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_the_erased_bundle_imports(self) -> None:
        keep = ("--keep-scope", str(self.repo), "--yes")
        self.ok("erase", "--bundle", str(self.bundle), *keep)
        self.fresh_install()
        self.ok("import", str(self.bundle))
        self.assertTrue(self.hits(WORD, "--all-projects"))
        self.assertEqual(self.hits(OTHER_WORD, "--all-projects"), [])

    def test_keep_session_and_keep_match(self) -> None:
        code, out = self.erase_bundle("--keep-match", WORD, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.sessions(), {KEEP})
        self.assertEqual(out["kept_sessions"], 1)
        self.export_again()
        code, out = self.erase_bundle("--keep-session", OTHER, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.sessions(), {OTHER})
        self.assertNotIn(WORD.encode(), self.data())

    def test_keep_drops_the_paths_of_removed_projects(self) -> None:
        other = str(self.other_repo)
        self.assertIn(other, read_manifest(self.bundle)["remotes"])
        self.assertIn(other.encode(), self.data())
        code, out = self.erase_bundle("--keep-scope", str(self.repo), "--yes")
        self.assertEqual(code, 0, out)
        unused = (
            "SELECT count(*) FROM scope"
            " WHERE id NOT IN (SELECT scope_id FROM event_row)"
        )
        self.assertEqual(self.count(unused), 0)
        orphan = (
            "SELECT count(*) FROM scope_path"
            " WHERE scope_id NOT IN (SELECT id FROM scope)"
        )
        self.assertEqual(self.count(orphan), 0)
        self.assertEqual(self.count("SELECT count(*) FROM scope"), 1)
        self.assertNotIn(other, read_manifest(self.bundle)["remotes"])
        self.assertNotIn(other.encode(), self.data())

    def export_again(self) -> None:
        """Write a new bundle of computer A in the place of the old one."""
        for path in self.bundle.iterdir():
            path.unlink()
        self.bundle.rmdir()
        self.export()

    def test_the_live_store_stays_and_needs_no_lock(self) -> None:
        live = store.db_path(self.home)
        before = sha(live)
        with (
            store.writer_lock(self.home, wait_s=0),
            mock.patch.object(cli_core, "WRITER_WAIT_S", 0),
        ):
            code, out = self.erase_bundle("--keep-session", KEEP, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(sha(live), before)
        self.assertTrue(self.hits(OTHER_WORD, "--all-projects"))

    def test_the_live_store_is_never_opened(self) -> None:
        nowhere = self.tmp / "no-home"
        argv = ("--bundle", str(self.bundle), "--keep-session", KEEP)
        code, out, _ = self.muninn(
            "erase", *argv, "--yes", env={"MUNINN_HOME": str(nowhere)}
        )
        self.assertEqual(code, 0, out)
        self.assertFalse(store.db_path(nowhere).exists())
        self.assertEqual(self.sessions(), {KEEP})

    def test_a_bad_bundle_changes_nothing(self) -> None:
        with (self.bundle / "muninn.sqlite").open("ab") as handle:
            handle.write(b"x")
        before = self.hashes()
        code, out = self.erase_bundle("--keep-session", KEEP, "--yes")
        self.assertEqual((code, out["error"]), (2, "bundle_invalid"))
        self.assertEqual(self.hashes(), before)

    def test_a_failed_write_changes_nothing(self) -> None:
        copy = self.tmp / "copy"
        shutil.copytree(self.bundle, copy)
        argv = ("--keep-session", KEEP, "--yes")
        code, out, _ = self.muninn("erase", "--bundle", str(copy), *argv)
        self.assertEqual(code, 0, out)
        before = self.hashes()
        mode = self.bundle.stat().st_mode & 0o777
        self.addCleanup(self.bundle.chmod, mode)
        self.bundle.chmod(0o500)
        try:
            code, _ = self.erase_bundle("--keep-session", KEEP, "--yes")
        except (OSError, sqlite3.Error):
            code = None
        self.bundle.chmod(mode)
        self.assertNotEqual(code, 0)
        self.assertEqual(self.hashes(), before)
        read_manifest(self.bundle)

    def test_refused_keep_selectors_change_nothing(self) -> None:
        before = self.hashes()
        nowhere = str(self.tmp / "nowhere")
        unknown = OTHER[:-1] + "9"
        both = ("--session", OTHER, "--keep-session", KEEP)
        cases = (
            (("--keep-scope", nowhere), "keep_scope_unknown"),
            (("--keep-session", unknown), "keep_session_unknown"),
            (("--keep-match", "zzqqxxjj"), "keep_nothing"),
            (both, "selector_conflict"),
        )
        for argv, error in cases:
            code, out = self.erase_bundle(*argv, "--yes")
            self.assertEqual((code, out.get("error")), (2, error), argv)
        code, out = self.erase_bundle("--yes")
        self.assertEqual((code, out.get("error")), (2, "selector_missing"))
        self.assertEqual(self.hashes(), before)

    def test_answer_and_log_hold_no_text(self) -> None:
        code, out = self.erase_bundle("--keep-match", WORD, "--yes")
        self.assertEqual(code, 0, out)
        text = json.dumps(out)
        log = (self.home / "calls.jsonl").read_text()
        self.assertTrue(log)
        for word in (WORD, OTHER_WORD):
            self.assertNotIn(word, text)
            self.assertNotIn(word, log)


class BundleTombstoneTests(BundleCase):
    """An erase in a bundle writes no tombstone and drops old ones."""

    def test_a_session_erase_writes_no_tombstone(self) -> None:
        self.assertIn(OTHER.encode(), self.data())
        code, out = self.erase_bundle("--session", OTHER, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["mode"], "session")
        self.assertEqual(self.sessions(), {KEEP, GONE})
        self.assertNotIn(OTHER.encode(), self.data())
        # The same erase on the live store writes a tombstone.
        self.ok("erase", "--session", OTHER, "--yes")
        self.assertGreater(rows(self.home, NAMES_OTHER)[0][0], 0)

    def test_a_match_erase_writes_no_tombstone(self) -> None:
        sql = "SELECT count(*) FROM tombstone"
        before = self.count(sql)
        code, out = self.erase_bundle("--match", OTHER_WORD, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["mode"], "match")
        self.assertEqual(self.count(sql), before)
        self.assertNotIn(OTHER_WORD.encode(), self.data())
        self.assertIn(OTHER.encode(), self.data())
        # The same erase on the live store writes tombstones.
        live = rows(self.home, sql)[0][0]
        self.ok("erase", "--match", OTHER_WORD, "--yes")
        self.assertGreater(rows(self.home, sql)[0][0], live)

    def test_keep_drops_the_tombstones_of_removed_sessions(self) -> None:
        self.assertGreater(self.count(NAMES_GONE), 0)
        journal = self.bundle / "tombstones.jsonl"
        self.assertIn(GONE.encode(), journal.read_bytes())
        code, out = self.erase_bundle("--keep-session", KEEP, "--yes")
        self.assertEqual(code, 0, out)
        self.assertGreater(out["removed"]["tombstones"], 0)
        self.assertGreater(out["removed"]["journal_lines"], 0)
        self.assertEqual(self.count(NAMES_GONE), 0)
        self.assertNotIn(GONE.encode(), self.data())
        read_manifest(self.bundle)

    def test_a_schema_4_bundle_becomes_schema_5(self) -> None:
        old = self.tmp / "old"
        old_bundle(old)
        argv = ("--bundle", str(old), "--match", OLD_WORD, "--yes")
        self.ok("erase", *argv)
        version = rows(old, "PRAGMA user_version")
        self.assertEqual(version, [(store_schema.SCHEMA_VERSION,)])
        data = (old / "muninn.sqlite").read_bytes()
        self.assertNotIn(OLD_WORD.encode(), data)
        read_manifest(old)
        names = {"manifest.json", "muninn.sqlite"}
        self.assertEqual(set(self.hashes(old)), names)
