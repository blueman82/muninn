"""Read a bundle folder: its manifest, its files and a private store copy."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from collections.abc import Generator
from contextlib import closing, contextmanager, suppress
from pathlib import Path
from typing import Any, cast

from muninn import platform_io, store, store_upgrade
from muninn.hook_retrieval import RECALL_ADVISORY, RECALL_OFF
from muninn.review_settings import FILE_NAME as LEARNING_FILE
from muninn.store_schema import SCHEMA_VERSION
from muninn.tombstone_names import TOMBSTONE_FILE
from muninn.tool_output_switch import OFF_FILE as TOOL_OUTPUT_OFF_FILE

__all__ = [
    "DB_FILE",
    "FORMAT",
    "MANIFEST",
    "SETTINGS",
    "BundleInvalidError",
    "backup",
    "bundle_store",
    "check_bundle",
    "read_manifest",
    "sha",
]

MANIFEST = "manifest.json"
FORMAT = "muninn-export"
SETTINGS = (LEARNING_FILE, RECALL_OFF, RECALL_ADVISORY, TOOL_OUTPUT_OFF_FILE)
DB_FILE = store.db_path(Path()).name
KNOWN = frozenset({DB_FILE, TOMBSTONE_FILE, *SETTINGS})


class BundleInvalidError(Exception):
    """The folder is not a good bundle.

    Attributes:
        release: The release to install first, for a store of schema 2 or 3.
    """

    def __init__(self, release: str | None = None) -> None:
        """Keep the release that the person must install first."""
        super().__init__("bundle_invalid")
        self.release = release


def sha(path: Path) -> str:
    """Return the hex SHA-256 of a file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def backup(source: sqlite3.Connection, target: Path) -> None:
    """Copy a whole database into a private file with the backup API."""
    os.close(platform_io.open_private(target, os.O_CREAT | os.O_RDWR))
    with closing(sqlite3.connect(target)) as dst:
        source.backup(dst)


def read_manifest(bundle: Path) -> dict[str, Any]:
    """Read ``manifest.json`` and check the names and hashes of its files.

    Args:
        bundle: The bundle folder.

    Returns:
        The manifest.

    Raises:
        BundleInvalidError: If the manifest or a file is bad.
    """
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
            good = good and sha(path) == digest
        except OSError as err:
            raise BundleInvalidError from err
        if not good:
            raise BundleInvalidError
    return manifest


def _marked(conn: sqlite3.Connection, version: int) -> bool:
    """Tell whether the format marker names ``version``."""
    rows = conn.execute(
        "SELECT singleton, format, version FROM store_meta"
    ).fetchall()
    return [tuple(row) for row in rows] == [(1, "muninn-knowledge", version)]


def _check_version(conn: sqlite3.Connection) -> int:
    """Return the schema of a bundle store, or refuse the bundle."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    try:
        if version in store.OLD_VERSIONS and _marked(conn, version):
            raise BundleInvalidError(store.OLD_RELEASE)
        if version not in (store_upgrade.PRIOR_VERSION, SCHEMA_VERSION):
            raise BundleInvalidError
        if not _marked(conn, version):
            raise BundleInvalidError
    except sqlite3.DatabaseError as err:
        raise BundleInvalidError from err
    return int(version)


def check_bundle(bundle: Path, *, pages: bool = False) -> None:
    """Refuse a bundle whose store is not a usable schema 4 or 5 store.

    Args:
        bundle: The bundle folder with a checked manifest.
        pages: Also run ``quick_check``. The manifest hash cannot show damage
            that was there before the export.

    Raises:
        BundleInvalidError: If the store of the bundle is not usable.
    """
    uri = (bundle / DB_FILE).absolute().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as src:
            _check_version(src)
            if pages:
                found = src.execute("PRAGMA quick_check(1)").fetchone()[0]
                if found != "ok":
                    raise BundleInvalidError
    except sqlite3.Error as err:
        raise BundleInvalidError from err


@contextmanager
def bundle_store(bundle: Path, home: Path) -> Generator[Path]:
    """Give a private upgraded copy of the store of a bundle.

    The copy lives in the data home and goes away at the end, also after an
    error. The bundle files do not change.

    Args:
        bundle: The bundle folder with a checked manifest.
        home: The data home, which already exists.

    Yields:
        The path of the schema 5 copy.

    Raises:
        BundleInvalidError: If the store of the bundle is not usable.
    """
    fd, name = tempfile.mkstemp(dir=home, prefix=".merge-", suffix=".sqlite")
    os.close(fd)
    copy = Path(name)
    try:
        uri = (bundle / DB_FILE).absolute().as_uri() + "?mode=ro"
        try:
            with closing(sqlite3.connect(uri, uri=True)) as src:
                _check_version(src)
                with closing(sqlite3.connect(copy)) as dst:
                    src.backup(dst)
            with closing(sqlite3.connect(copy, isolation_level=None)) as conn:
                if _check_version(conn) == store_upgrade.PRIOR_VERSION:
                    store_upgrade.upgrade_schema4(conn)
        except sqlite3.Error as err:
            raise BundleInvalidError from err
        yield copy
    finally:
        for path in (copy, Path(f"{copy}-journal")):
            with suppress(OSError):
                path.unlink()
