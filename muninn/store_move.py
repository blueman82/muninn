"""Export the store to a bundle folder and import it on another computer.

A bundle is one folder with ``manifest.json`` and copies of the data files
(ADR 0031). Import never merges: it replaces a store with no owner data.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, cast

from muninn import file_sync, platform_io, store
from muninn.hook_retrieval import RECALL_ADVISORY, RECALL_OFF
from muninn.review_settings import FILE_NAME as LEARNING_FILE
from muninn.tombstone_names import TOMBSTONE_FILE
from muninn.tool_output_switch import OFF_FILE as TOOL_OUTPUT_OFF_FILE

__all__ = [
    "BundleInvalidError",
    "StoreExistsError",
    "TargetExistsError",
    "export_bundle",
    "import_bundle",
]

MANIFEST = "manifest.json"
FORMAT = "muninn-export"
SETTINGS = (LEARNING_FILE, RECALL_OFF, RECALL_ADVISORY, TOOL_OUTPUT_OFF_FILE)
DB_FILE = store.db_path(Path()).name
KNOWN = frozenset({DB_FILE, TOMBSTONE_FILE, *SETTINGS})
# A store with a row in one of these tables holds the owner's data.
OWNER_TABLES = (
    "event_row",
    "knowledge",
    "tombstone",
    "scrub_record",
    "memory_candidate",
    "review_request",
)
_COUNT_SQL = {
    "events": "SELECT count(*) FROM event_row",
    "tool_output": "SELECT count(*) FROM event_row WHERE kind='tool_output'",
    "knowledge": "SELECT count(*) FROM knowledge",
    "tombstones": "SELECT count(*) FROM tombstone",
    "raw_lines": "SELECT count(*) FROM raw_line",
    "scrub_records": "SELECT count(*) FROM scrub_record",
}


class BundleInvalidError(Exception):
    """The folder is not a good bundle."""


class TargetExistsError(Exception):
    """The export folder holds a file."""


class StoreExistsError(Exception):
    """The data home already holds owner data."""


def _write_private(path: Path, data: bytes) -> None:
    """Write a 0600 file that replaces any earlier file of the same name."""
    fd = platform_io.open_private(path, os.O_CREAT | os.O_WRONLY)
    try:
        os.ftruncate(fd, 0)
        view = memoryview(data)
        while view:  # os.write may be short
            view = view[os.write(fd, view) :]
        file_sync.sync_fd(fd)
    finally:
        os.close(fd)


def _sha(path: Path) -> str:
    """Return the hex SHA-256 of a file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Count the rows that an export or import reports."""
    return {
        k: conn.execute(sql).fetchone()[0] for k, sql in _COUNT_SQL.items()
    }


def _backup(source: sqlite3.Connection, target: Path) -> None:
    """Copy a whole database into a private file with the backup API."""
    os.close(platform_io.open_private(target, os.O_CREAT | os.O_RDWR))
    with closing(sqlite3.connect(target)) as dst:
        source.backup(dst)


def _copy_store(home: Path, bundle: Path) -> dict[str, Any]:
    """Write the store and the journal into ``bundle``; return the answer."""
    try:
        src = store.connect_ro(store.db_path(home))
    except store.HotJournalError:
        raise store.StoreUnavailableError("hot journal") from None
    with closing(src):
        _backup(src, store.db_path(bundle))
        counts = _counts(src)
        backfill = src.execute("SELECT count(*) FROM raw_backfill").fetchone()
    names = [DB_FILE]
    for name in (TOMBSTONE_FILE, *SETTINGS):
        if (home / name).is_file():
            _write_private(bundle / name, (home / name).read_bytes())
            names.append(name)
    return {"files": names, "counts": counts, "raw_backfill": backfill[0]}


def export_bundle(home: Path, target: Path, wait_s: float) -> dict[str, Any]:
    """Write a bundle of the data home into ``target``.

    Args:
        home: Data home.
        target: Folder that does not exist or is empty.
        wait_s: How long to wait for the writer lock.

    Returns:
        The export answer: ``to``, ``files``, ``counts`` and ``raw_backfill``.

    Raises:
        TargetExistsError: If ``target`` holds a file.
        store.StoreUnavailableError: If there is no store or a hot journal.
        store.BusyError: If the writer lock stays busy.
    """
    target = target.absolute()
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise TargetExistsError
    if not store.db_path(home).is_file():
        raise store.StoreUnavailableError("no store")
    made = not target.exists()
    with store.writer_lock(home, wait_s=wait_s):
        store.ensure_private_dir(target)
        try:
            out = _copy_store(home, target)
            files = {name: _sha(target / name) for name in out["files"]}
            manifest = {
                "format": FORMAT,
                "home": str(Path.home().resolve()),
                "files": files,
            }
            store.write_json_atomic(target / MANIFEST, manifest)
        except BaseException:
            if made:
                shutil.rmtree(target, ignore_errors=True)
            raise
    return {"to": str(target), **out}


def _read_manifest(bundle: Path) -> dict[str, Any]:
    """Read ``manifest.json`` and check the names and hashes of its files."""
    try:
        raw: object = json.loads((bundle / MANIFEST).read_bytes())
    except (OSError, ValueError) as err:
        raise BundleInvalidError from err
    if not isinstance(raw, dict):
        raise BundleInvalidError
    manifest = cast("dict[str, Any]", raw)
    names: object = manifest.get("files")
    if manifest.get("format") != FORMAT or not isinstance(names, dict):
        raise BundleInvalidError
    files = cast("dict[str, object]", names)
    if DB_FILE not in files or not set(files) <= KNOWN:
        raise BundleInvalidError
    for name, digest in files.items():
        path = bundle / name
        try:
            good = path.is_file() and not path.is_symlink()
            good = good and _sha(path) == digest
        except OSError as err:
            raise BundleInvalidError from err
        if not good:
            raise BundleInvalidError
    return manifest


def _holds_owner_data(home: Path) -> bool:
    """Tell whether the data home holds a store with owner data."""
    journal = home / TOMBSTONE_FILE
    if journal.is_file() and journal.stat().st_size > 0:
        return True
    db = store.db_path(home)
    if not db.is_file() or db.stat().st_size == 0:
        return False
    uri = db.absolute().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_schema")
            }
            return any(
                conn.execute(f"SELECT 1 FROM {name} LIMIT 1").fetchone()
                for name in OWNER_TABLES
                if name in tables
            )
    except sqlite3.Error as err:
        raise store.StoreUnavailableError("cannot read the store") from err


def _add_aliases(conn: sqlite3.Connection, old: str, new: str) -> int:
    """Map each path under the old home to the same path under the new one."""
    prefix = old + os.sep
    paths = [
        (row[0], row[1])
        for row in conn.execute(
            "SELECT cwd, scope_id FROM scope_path"
            " UNION ALL SELECT key, id FROM scope"
        )
        if row[0].startswith(prefix)
    ]
    added = 0
    for path, scope_id in paths:
        added += conn.execute(
            "INSERT OR IGNORE INTO scope_path(cwd, scope_id, method)"
            " VALUES (?, ?, 'alias')",
            (new + path[len(old) :], scope_id),
        ).rowcount
    return added


def import_bundle(home: Path, bundle: Path, wait_s: float) -> dict[str, Any]:
    """Replace an empty store of the data home with the store of a bundle.

    Args:
        home: Data home.
        bundle: Folder that ``export_bundle`` wrote.
        wait_s: How long to wait for the writer lock.

    Returns:
        The import answer: ``files``, ``counts`` and ``aliases``.

    Raises:
        BundleInvalidError: If the bundle is missing, changed or not a store.
        StoreExistsError: If the data home holds owner data.
        store.BusyError: If the writer lock stays busy.
    """
    manifest = _read_manifest(bundle)
    try:
        source = store.connect_ro(store.db_path(bundle))
    except store.StoreUnavailableError as err:
        raise BundleInvalidError from err
    with closing(source), store.writer_lock(home, wait_s=wait_s):
        if _holds_owner_data(home):
            raise StoreExistsError
        _backup(source, store.db_path(home))
        for name in manifest["files"]:
            if name != DB_FILE:
                _write_private(home / name, (bundle / name).read_bytes())
        for name in SETTINGS:
            if name not in manifest["files"]:
                (home / name).unlink(missing_ok=True)
        old, new = manifest.get("home"), str(Path.home().resolve())
        with closing(store.connect_rw(store.db_path(home))) as conn:
            added = 0
            if isinstance(old, str) and old != new:
                conn.execute("BEGIN IMMEDIATE")
                added = _add_aliases(conn, old, new)
                conn.execute("COMMIT")
            return {
                "files": sorted(manifest["files"]),
                "counts": _counts(conn),
                "aliases": added,
            }
