"""Contain and validate an existing marked store without replacing its file."""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path

from install import record, snapshot_io
from install.context import Ctx, StepFailedError
from install.record import Record
from muninn import (
    cli_core,
    file_sync,
    review_requests,
    store,
    store_upgrade,
)
from muninn.tombstones import reapply_tombstones


def _fence_current(conn: sqlite3.Connection) -> None:
    """Fence all abandoned attempts."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        review_requests.recover_attempts(conn, time.time())
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _check_current(conn: sqlite3.Connection) -> None:
    """Validate current data."""
    if conn.execute("PRAGMA foreign_key_check").fetchone() is not None or (
        [row[0] for row in conn.execute("PRAGMA quick_check")] != ["ok"]
    ):
        raise StepFailedError("current_store_invalid")


def _is_prior(path: Path) -> bool:
    """Tell whether the file is a schema 4 store, reading it read-only."""
    uri = path.absolute().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            return store_upgrade.is_prior_store(conn)
    except sqlite3.Error:
        return False


def _record_mutation(ctx: Ctx, rec: Record, path: Path) -> None:
    """Record that the current file may change from here on."""
    rec["store"] = {
        "phase": "current_mutation_possible",
        "path": str(path),
        "file_identity": [path.stat().st_dev, path.stat().st_ino],
    }
    record.save(ctx, rec)


def prepare_current(ctx: Ctx, rec: Record) -> Path:
    """Maintain a verified current file without replacing its pathname."""
    path = store.db_path(ctx.data)
    with (
        store.writer_lock(ctx.data, wait_s=cli_core.WRITER_WAIT_S),
        snapshot_io.validated(path) as revalidate,
    ):
        try:
            if _is_prior(path):
                # The copy comes first and the lock is the one held here.
                _record_mutation(ctx, rec, path)
                with closing(store.connect_rw(path)):
                    revalidate()
            with closing(store.connect_ro(path)) as conn:
                revalidate()
                store.assert_store_format(conn)
        except store.StoreUnavailableError as exc:
            raise StepFailedError(str(exc)) from exc
        _record_mutation(ctx, rec, path)
        with closing(store.connect_rw(path)) as conn:
            revalidate()
            reapply_tombstones(conn, ctx.data)
        with closing(store.connect_rw(path)) as conn:
            revalidate()
            _fence_current(conn)
            _check_current(conn)
            revalidate()
        file_sync.sync_path(path)
        revalidate()
        rec["store"]["phase"] = "current_prepared"
        record.save(ctx, rec)
    return path
