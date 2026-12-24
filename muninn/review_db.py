"""Open the store for one short learning write."""

from __future__ import annotations

import sqlite3
from collections.abc import Generator
from contextlib import closing, contextmanager
from pathlib import Path

from muninn import store

# A commit that waits for a reader keeps each new reader out, so the
# background writers wait only this long. A later try repeats the work.
COMMIT_WAIT_MS = 1000


def is_contention(error: sqlite3.OperationalError) -> bool:
    """Recognize only SQLite's primary busy and locked result codes."""
    code = getattr(error, "sqlite_errorcode", None)
    return isinstance(code, int) and code & 0xFF in (
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
    )


@contextmanager
def database(
    home: Path, *, transaction: bool = True
) -> Generator[sqlite3.Connection]:
    """Close SQLite before releasing the non-reentrant writer descriptor."""
    with (
        store.writer_lock(home, wait_s=0),
        closing(store.connect_rw(store.db_path(home))) as conn,
    ):
        conn.execute(f"PRAGMA busy_timeout={COMMIT_WAIT_MS}")
        if transaction:
            conn.execute("BEGIN IMMEDIATE")
        before = conn.total_changes
        try:
            yield conn
            if conn.total_changes == before:
                # Also a commit with no change waits for each reader.
                conn.rollback()
            elif transaction:
                conn.commit()
        except BaseException:
            conn.rollback()
            raise
