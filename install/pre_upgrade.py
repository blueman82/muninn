"""Copy a store that the new release migrates, before any writer opens it."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path

from install import record
from install.constants import PRE_UPGRADE_PREFIX
from install.context import Ctx, StepFailedError
from install.record import Record
from muninn import file_sync, platform_io, store_migrate


def _read_only(path: Path) -> sqlite3.Connection:
    """Open a store file read-only, with no format check."""
    return sqlite3.connect(
        path.absolute().as_uri() + "?mode=ro", uri=True, isolation_level=None
    )


def _events(conn: sqlite3.Connection) -> int:
    """Count the events of a store."""
    return conn.execute("SELECT count(*) FROM event").fetchone()[0]


def _copy(source: Path, copy: Path) -> None:
    """Copy the store into a new private file and check the copy.

    Raises:
        StepFailedError: If the name is taken or the copy fails its check.
    """
    try:
        fd = platform_io.open_private(copy, os.O_CREAT | os.O_EXCL | os.O_RDWR)
    except FileExistsError as exc:
        raise StepFailedError("snapshot_exists") from exc
    os.close(fd)
    with (
        closing(_read_only(source)) as src,
        closing(sqlite3.connect(copy, isolation_level=None)) as dst,
    ):
        src.backup(dst)
        ok = [row[0] for row in dst.execute("PRAGMA quick_check")] == ["ok"]
        if not ok or _events(dst) != _events(src):
            raise StepFailedError("snapshot_invalid")
    file_sync.sync_path(copy)


def keep_copy(ctx: Ctx, rec: Record, path: Path) -> bool:
    """Keep a private copy of a schema-2 or schema-3 store to migrate.

    The caller holds the writer lock, so no writer migrates the store
    first. The copy stays after a good upgrade (ADR 0011).

    Args:
        ctx: Installer context with the data directory.
        rec: The run record. It gets ``snapshot`` with the copy's name.
        path: The store file.

    Returns:
        True when the store needs a migration and the copy exists.

    Raises:
        StepFailedError: If the copy's name is taken or the copy is bad.
    """
    try:
        with closing(_read_only(path)) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.Error:
        return False  # the format check of the caller reports the store
    if version not in (store_migrate.FROM_VERSION, store_migrate.V3_VERSION):
        return False
    copy = ctx.data / f"{PRE_UPGRADE_PREFIX}{rec['sha'][:12]}"
    _copy(path, copy)
    rec["snapshot"] = {"name": copy.name}
    record.save(ctx, rec)
    return True
