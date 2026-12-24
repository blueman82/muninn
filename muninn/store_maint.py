"""Open the store for a maintenance write, or write the full store again.

SQLite moves rows between pages and keeps the bytes at the first position,
also with ``secure_delete``. Only VACUUM removes them.
"""

from __future__ import annotations

import contextlib
import shutil
import sqlite3
from collections.abc import Callable, Generator
from pathlib import Path

from muninn import store
from muninn.erase_busy import refuse_if_read
from muninn.review_db import COMMIT_WAIT_MS, is_contention
from muninn.store_check import stop_checks
from muninn.store_mark import mark_clean
from muninn.tombstone_names import TOMBSTONE_FILE
from muninn.tombstones import reapply_tombstones

# ponytail: untuned guesses; retune from real colleague databases.
FREE_WARN_RATIO = 0.25
FREE_WARN_BYTES = 64 * 1024**2


@contextlib.contextmanager
def maintenance_connection(
    home: Path, *, wait_s: float, commit_ms: int = 5000
) -> Generator[sqlite3.Connection]:
    """Yield a read-write store with the writer lock held.

    Recorded erasure is finished first, so a crash between an erase intent
    and its commit cannot bring erased text back (ADR 0012).

    Args:
        home: Data directory.
        wait_s: How long to wait for the writer lock.
        commit_ms: How long a commit waits for readers. It keeps new
            readers out for that time.

    Yields:
        An autocommit read-write connection, closed on exit.

    Raises:
        store.StoreUnavailableError: If there is no store.
        store.BusyError: If the writer lock stays busy for ``wait_s``, or if
            a store check does not stop.
    """
    if not store.db_path(home).is_file():
        raise store.StoreUnavailableError("store is absent")
    with store.writer_lock(home, wait_s=wait_s):
        stop_checks(home)
        conn = store.connect_rw(store.db_path(home))
        try:
            conn.execute(f"PRAGMA busy_timeout={commit_ms}")
            reapply_tombstones(conn, home)
            yield conn
        finally:
            conn.close()


def finish_erasure(
    home: Path, done: tuple[int, ...] | None, wait_s: float = 0
) -> tuple[int, ...] | None:
    """Complete recorded erasure if the record changed since the last time.

    Args:
        home: Data directory.
        done: The result of the last call, or None for the first one.
        wait_s: How long to wait for the writer lock.

    Returns:
        The identity, size and time of the completed record, empty without a
        record. ``done`` if a writer or a reader is active, so that the next
        call tries again.
    """
    # Taken before the lock: a line that comes later gives one more run.
    try:
        stat = (home / TOMBSTONE_FILE).stat()
        found = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
    except FileNotFoundError:
        found = ()
    if found == done:
        return done
    try:
        with (
            refuse_if_read(),
            maintenance_connection(
                home, wait_s=wait_s, commit_ms=COMMIT_WAIT_MS
            ),
        ):
            return found
    except (store.StoreUnavailableError, store.BusyError):
        return done


def _pages(conn: sqlite3.Connection) -> tuple[int, int, int]:
    """Read the number of pages, the number of free ones and their size."""
    pages, unused, size = (
        conn.execute(f"PRAGMA {name}").fetchone()[0]
        for name in ("page_count", "freelist_count", "page_size")
    )
    return pages, unused, size


def wastes_space(conn: sqlite3.Connection) -> bool:
    """Tell if free pages are a large part of the store file.

    Both a ratio and a size must be exceeded, so that a small file with a
    high free share does not count.

    Args:
        conn: Any open connection to the store.

    Returns:
        True if a VACUUM returns much disk space.
    """
    pages, unused, size = _pages(conn)
    return unused > FREE_WARN_RATIO * pages and unused * size > FREE_WARN_BYTES


def vacuum(conn: sqlite3.Connection, home: Path) -> None:
    """Write the full store again, if the disk has space for it.

    VACUUM writes the pages in use to a temporary copy and to the rollback
    journal, so it needs two times their size of free disk.

    Args:
        conn: Autocommit read-write connection, with the writer lock held.
        home: Data directory.

    Raises:
        ValueError: If the disk is too full to hold both copies.
    """
    pages, unused, size = _pages(conn)
    need = 2 * (pages - unused) * size
    free = shutil.disk_usage(home).free
    if free < need:
        raise ValueError(f"need {need} bytes free, have {free}")
    conn.execute("VACUUM")


def clear_unused(
    conn: sqlite3.Connection,
    home: Path,
    left: list[str],
    scan: Callable[[], list[str]],
) -> dict[str, object]:
    """Vacuum one time if the store file holds text that was erased.

    The erase is committed, so a vacuum that stops gives a note and no error.

    Args:
        conn: Autocommit read-write connection, with the writer lock held.
        home: Data directory.
        left: What the first scan found.
        scan: Looks for the same text again, and returns the files.

    Returns:
        ``residue``, with 0 for nothing, and ``residue_note`` with the reason
        if the vacuum did not run.
    """
    name = store.db_path(home).name
    if name not in left:
        return {"residue": left or 0}
    try:
        vacuum(conn, home)
        mark_clean(home)
    except (ValueError, OSError, sqlite3.Error) as exc:
        reason = "the store cannot be written again"
        if isinstance(exc, ValueError):
            reason = str(exc)
        elif isinstance(exc, sqlite3.OperationalError) and is_contention(exc):
            reason = "a read is active"
        note = f"text is in empty space, {reason}: the poller clears it later"
        return {"residue": left, "residue_note": note}
    if name not in scan():
        left = [found for found in left if found != name]
    return {"residue": left or 0}
