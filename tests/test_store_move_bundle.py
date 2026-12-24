"""Export writes a private bundle. Import checks it and does not merge.

Synthetic Codex rollouts, temp homes and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import stat
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from muninn import cli_core, store
from tests.store_move_support import MoveCase, rows, sha

EVENTS = "SELECT count(*) FROM event_row"
TOMBSTONES = "SELECT count(*) FROM tombstone"
KNOWN = {
    "muninn.sqlite",
    "tombstones.jsonl",
    "learning.json",
    "recall.off",
    "recall.advisory",
    "tool-output.off",
}


def mode(path: Path) -> int:
    """Return the permission bits of a path.

    Args:
        path: A file or a folder.

    Returns:
        The mode bits, for example 0o600.
    """
    return stat.S_IMODE(path.stat().st_mode)


class BundleTests(MoveCase):
    """Export writes a private bundle, and import checks it."""

    def test_bundle_is_private_and_listed(self) -> None:
        aside = self.home / "muninn.sqlite.recovery-1"
        aside.write_bytes(b"old copy")
        aside.chmod(0o600)
        out = self.export()
        self.assertEqual(out["to"], str(self.bundle))
        self.assertEqual(mode(self.bundle), 0o700)
        manifest = json.loads((self.bundle / "manifest.json").read_text())
        self.assertEqual(manifest["format"], "muninn-export")
        files = manifest["files"]
        self.assertLessEqual(set(files), KNOWN)
        self.assertIn("muninn.sqlite", files)
        self.assertIn("tombstones.jsonl", files)
        self.assertEqual(sorted(out["files"]), sorted(files))
        names = {path.name for path in self.bundle.iterdir()}
        self.assertEqual(names, set(files) | {"manifest.json"})
        for name, digest in files.items():
            self.assertEqual(sha(self.bundle / name), digest)
        for path in self.bundle.iterdir():
            self.assertEqual(mode(path), 0o600, path.name)

    def test_export_into_an_empty_folder(self) -> None:
        self.bundle.mkdir()
        self.export()
        self.assertTrue((self.bundle / "muninn.sqlite").exists())

    def test_export_refuses_a_folder_with_a_file(self) -> None:
        self.bundle.mkdir()
        keep = self.bundle / "keep.txt"
        keep.write_text("mine")
        code, out, _ = self.muninn("export", "--to", str(self.bundle))
        self.assertEqual((code, out["error"]), (2, "export_target_exists"))
        names = [path.name for path in self.bundle.iterdir()]
        self.assertEqual(names, ["keep.txt"])
        self.assertEqual(keep.read_text(), "mine")

    def test_export_without_a_store(self) -> None:
        empty = self.tmp / "empty"
        self.env["MUNINN_HOME"] = str(empty)
        code, out, _ = self.muninn("export", "--to", str(self.bundle))
        self.assertEqual((code, out["error"]), (4, "store_unavailable"))
        self.assertFalse(self.bundle.exists())
        self.assertFalse(store.db_path(empty).exists())

    def test_export_counts_unarchived_sources(self) -> None:
        first = self.ok("export", "--to", str(self.tmp / "one"))
        self.assertEqual(first["raw_backfill"], 0)
        with closing(sqlite3.connect(store.db_path(self.home))) as conn:
            conn.execute(
                "INSERT INTO raw_backfill(source_id)"
                " SELECT min(id) FROM source"
            )
            conn.commit()
        second = self.ok("export", "--to", str(self.tmp / "two"))
        self.assertEqual(second["raw_backfill"], 1)

    def test_import_refuses_an_existing_store(self) -> None:
        self.moved()
        before = sha(store.db_path(self.home))
        code, out, _ = self.muninn("import", str(self.bundle))
        self.assertEqual((code, out["error"]), (2, "store_exists"))
        self.assertEqual(sha(store.db_path(self.home)), before)

    def test_export_waits_for_the_writer(self) -> None:
        with (
            store.writer_lock(self.home, wait_s=0),
            mock.patch.object(cli_core, "WRITER_WAIT_S", 0),
        ):
            code, out, _ = self.muninn("export", "--to", str(self.bundle))
        self.assertEqual((code, out["error"]), (3, "busy"))

    def test_import_waits_for_the_writer(self) -> None:
        self.export()
        self.fresh_install()
        with (
            store.writer_lock(self.home, wait_s=0),
            mock.patch.object(cli_core, "WRITER_WAIT_S", 0),
        ):
            code, out, _ = self.muninn("import", str(self.bundle))
        self.assertEqual((code, out["error"]), (3, "busy"))
        self.assertEqual(rows(self.home, EVENTS), [(0,)])

    def test_import_refuses_a_tombstone_journal(self) -> None:
        self.export()
        self.fresh_install()
        journal = self.home / "tombstones.jsonl"
        journal.write_text('{"note": "kept"}\n')
        journal.chmod(0o600)
        before = sha(store.db_path(self.home))
        code, out, _ = self.muninn("import", str(self.bundle))
        self.assertEqual((code, out["error"]), (2, "store_exists"))
        self.assertEqual(journal.read_text(), '{"note": "kept"}\n')
        self.assertEqual(sha(store.db_path(self.home)), before)

    def test_import_refuses_a_bad_manifest(self) -> None:
        self.export()
        cases = ("gone", "{not json", '{"format": "other", "files": {}}')
        for n, text in enumerate(cases):
            copy = self.tmp / f"copy{n}"
            shutil.copytree(self.bundle, copy)
            path = copy / "manifest.json"
            if text == "gone":
                path.unlink()
            else:
                path.write_text(text)
            self.computer_b(f"B{n}")
            code, out, _ = self.muninn("import", str(copy))
            self.assertEqual((code, out["error"]), (2, "bundle_invalid"))
            self.assertFalse(store.db_path(self.home).exists(), text)

    def test_import_refuses_an_old_store_format(self) -> None:
        self.export()
        path = self.bundle / "muninn.sqlite"
        path.unlink()
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("CREATE TABLE note(text TEXT)")
            conn.commit()
        manifest_path = self.bundle / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["files"]["muninn.sqlite"] = sha(path)
        manifest_path.write_text(json.dumps(manifest))
        self.computer_b()
        code, out, _ = self.muninn("import", str(self.bundle))
        self.assertEqual((code, out["error"]), (2, "bundle_invalid"))
        self.assertFalse(store.db_path(self.home).exists())

    def test_import_refuses_damage_from_before_the_export(self) -> None:
        path = store.db_path(self.home)
        with closing(sqlite3.connect(path)) as conn:
            size = conn.execute("PRAGMA page_size").fetchone()[0]
            page = conn.execute(
                "SELECT rootpage FROM sqlite_schema WHERE name='event_cwd'"
            ).fetchone()[0]
        with path.open("r+b") as handle:
            # Bytes 3 and 4 of a page hold its number of cells.
            handle.seek((page - 1) * size + 3)
            handle.write(bytes(2))
        self.export()
        self.computer_b()
        for flags in ((), ("--merge",)):
            code, out, _ = self.muninn("import", str(self.bundle), *flags)
            self.assertEqual((code, out["error"]), (2, "bundle_invalid"))
            self.assertFalse(store.db_path(self.home).exists())

    def test_a_bad_bundle_keeps_the_fresh_store(self) -> None:
        self.export()
        with (self.bundle / "muninn.sqlite").open("ab") as handle:
            handle.write(b"x")
        self.fresh_install()
        code, out, _ = self.muninn("import", str(self.bundle))
        self.assertEqual((code, out["error"]), (2, "bundle_invalid"))
        self.assertEqual(rows(self.home, EVENTS), [(0,)])
        self.assertEqual(rows(self.home, TOMBSTONES), [(0,)])

    def test_import_refuses_a_changed_file(self) -> None:
        self.export()
        with (self.bundle / "muninn.sqlite").open("ab") as handle:
            handle.write(b"x")
        self.computer_b()
        code, out, _ = self.muninn("import", str(self.bundle))
        self.assertEqual((code, out["error"]), (2, "bundle_invalid"))
        self.assertFalse(store.db_path(self.home).exists())
        self.assertFalse((self.home / "tombstones.jsonl").exists())

    def test_import_refuses_unknown_names(self) -> None:
        self.export()
        outside = self.tmp / "outside"
        outside.write_bytes(b"x")
        digest = hashlib.sha256(b"x").hexdigest()
        for n, name in enumerate(("../outside", "notes.txt")):
            copy = self.tmp / f"copy{n}"
            shutil.copytree(self.bundle, copy)
            (copy / "notes.txt").write_bytes(b"x")
            path = copy / "manifest.json"
            manifest = json.loads(path.read_text())
            manifest["files"][name] = digest
            path.write_text(json.dumps(manifest))
            self.computer_b(f"B{n}")
            code, out, _ = self.muninn("import", str(copy))
            self.assertEqual((code, out["error"]), (2, "bundle_invalid"))
            self.assertFalse(store.db_path(self.home).exists(), name)
        self.assertEqual(outside.read_bytes(), b"x")

    def test_import_refuses_a_missing_bundle(self) -> None:
        self.computer_b()
        code, out, _ = self.muninn("import", str(self.tmp / "nothing"))
        self.assertEqual((code, out["error"]), (2, "bundle_invalid"))
        self.assertFalse(store.db_path(self.home).exists())

    def test_imported_files_are_private(self) -> None:
        self.ok("learn", "on")
        self.moved()
        self.assertEqual(mode(self.home), 0o700)
        for name in ("muninn.sqlite", "tombstones.jsonl", "learning.json"):
            self.assertEqual(mode(self.home / name), 0o600, name)


if __name__ == "__main__":
    unittest.main()
