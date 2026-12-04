"""Upgrade a schema 4 store to schema 5 and keep a copy of the old store."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing, suppress
from pathlib import Path

from muninn import file_sync, platform_io
from muninn.store_schema import (
    PRIOR_VERSION,
    SCHEMA_VERSION,
    UPGRADE_V5_SQL,
    execute_script,
)

__all__ = [
    "SNAPSHOT_NAME",
    "UpgradeError",
    "is_prior_store",
    "snapshot_path",
    "upgrade_in_place",
    "upgrade_schema4",
    "write_snapshot",
]

SNAPSHOT_NAME = "muninn.sqlite.pre-upgrade-schema4"


class UpgradeError(Exception):
    """The copy of the old store failed, so the store stays at schema 4."""


def snapshot_path(db: Path) -> Path:
    """Return the file name of the copy that an upgrade of ``db`` writes.

    Args:
        db: The database file.

    Returns:
        The copy path beside the database.
    """
    return db.parent / SNAPSHOT_NAME


def is_prior_store(conn: sqlite3.Connection) -> bool:
    """Tell whether a store is a marked schema 4 store.

    Args:
        conn: Any open connection.

    Returns:
        True when the user version and the format marker say schema 4.
    """
    if conn.execute("PRAGMA user_version").fetchone()[0] != PRIOR_VERSION:
        return False
    try:
        rows = conn.execute(
            "SELECT singleton, format, version FROM store_meta"
        ).fetchall()
    except sqlite3.OperationalError:
        return False
    return [tuple(row) for row in rows] == [
        (1, "muninn-knowledge", PRIOR_VERSION)
    ]


def _check_copy(target: Path) -> None:
    """Require a copy that has schema 4 and passes the integrity check."""
    uri = target.absolute().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as copy:
        version = copy.execute("PRAGMA user_version").fetchone()[0]
        check = copy.execute("PRAGMA integrity_check").fetchone()[0]
    if version != PRIOR_VERSION or check != "ok":
        raise UpgradeError("upgrade_copy_failed")


def write_snapshot(conn: sqlite3.Connection, db: Path) -> None:
    """Copy a schema 4 store with the backup API before its upgrade.

    The copy never replaces a file or a folder that has its name.

    Args:
        conn: A connection to the store, with no open transaction.
        db: The database file that ``conn`` reads.

    Raises:
        UpgradeError: If the copy cannot be written or does not pass.
    """
    target = snapshot_path(db)
    try:
        fd = platform_io.open_private(
            target, os.O_CREAT | os.O_EXCL | os.O_RDWR
        )
    except OSError as exc:
        raise UpgradeError("upgrade_copy_failed") from exc
    os.close(fd)
    try:
        with closing(sqlite3.connect(target)) as dst:
            conn.backup(dst)
        _check_copy(target)
        fd = platform_io.open_private(target, os.O_RDWR)
        try:
            file_sync.sync_fd(fd)
        finally:
            os.close(fd)
    except (sqlite3.Error, OSError, UpgradeError) as exc:
        with suppress(OSError):
            target.unlink()
        raise UpgradeError("upgrade_copy_failed") from exc


def upgrade_schema4(conn: sqlite3.Connection) -> None:
    """Upgrade a schema 4 store to schema 5 in one transaction.

    The caller holds the writer lock. This function writes no copy.

    Args:
        conn: Autocommit writer connection.

    Raises:
        sqlite3.DatabaseError: If the upgrade fails.
        sqlite3.IntegrityError: If the foreign key check fails.
    """
    # The pragma has no effect inside a transaction. The table rebuild must
    # not cascade a delete into the tables that refer to ``source``.
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            execute_script(conn, UPGRADE_V5_SQL)
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            if conn.execute("PRAGMA foreign_key_check").fetchone():
                raise sqlite3.IntegrityError("foreign_key_check")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def upgrade_in_place(conn: sqlite3.Connection, db: Path) -> None:
    """Write the copy of a schema 4 store, then upgrade it.

    Args:
        conn: Autocommit writer connection under the writer lock.
        db: The database file.

    Raises:
        UpgradeError: If the copy fails. The store does not change.
    """
    write_snapshot(conn, db)
    upgrade_schema4(conn)
