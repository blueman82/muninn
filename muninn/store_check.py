"""Give doctor a private copy of the store, so that it keeps no writer out."""

from __future__ import annotations

import contextlib
import ctypes
import fcntl
import os
import sqlite3
import time
from collections.abc import Generator
from pathlib import Path

from muninn import store
from muninn.platform_lock import try_lock

# SQLite asks after this number of pages or steps if the check must stop.
_STEPS = 1000
# An erase waits this long for a check to drop its copy.
_STOP_WAIT_S = 5.0


class NotCheckedError(Exception):
    """There is no copy, or an erase needs it to go away."""

    def __init__(self, why: str) -> None:
        """Name the reason in the text that doctor shows."""
        super().__init__(f"not checked: {why}")


def stopped(exc: sqlite3.Error) -> bool:
    """Tell whether an erase stopped the read, which is not a fault."""
    code = getattr(exc, "sqlite_errorcode", None)
    return code == sqlite3.SQLITE_INTERRUPT


def lock_free(home: Path) -> bool:
    """Tell whether the writer lock is free right now, with no wait.

    Args:
        home: Data directory.

    Returns:
        False also when the lock file cannot be opened.
    """
    try:
        with store.writer_lock(home, wait_s=0):
            return True
    except (store.BusyError, OSError):
        return False


def _copy_path(home: Path) -> Path:
    """Name the copy. Erase and doctor report a file with this prefix."""
    return home / f"{store.RECOVERY_PREFIX}check"


def _mark(home: Path) -> int:
    """Read the time that an erase leaves on the lock file."""
    return (home / "writer.lock").stat().st_mtime_ns


def stop_checks(home: Path) -> None:
    """End each check that runs, so that no copy keeps erased text.

    Args:
        home: Data directory. The caller holds its writer lock, so no new
            check can start.

    Raises:
        store.BusyError: If a check does not end.
    """
    (home / "writer.lock").touch(0o600)
    fd = os.open(home, os.O_RDONLY)
    try:
        deadline = time.monotonic() + _STOP_WAIT_S
        while True:
            try:
                try_lock(fd)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise store.BusyError("a store check runs") from None
                time.sleep(0.01)
    finally:
        os.close(fd)
    if _copy_path(home).exists():
        _copy_path(home).unlink()


def _clone(source: Path, target: Path) -> None:
    """Share the disk blocks of a file with a new file.

    ``cp -c`` is not a substitute: it copies all bytes when the volume
    cannot share blocks.

    Raises:
        OSError: If the volume cannot share blocks or the target exists.
    """
    library = ctypes.CDLL(None, use_errno=True)
    if library.clonefile(os.fsencode(source), os.fsencode(target), 0):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _open_copy(live: sqlite3.Connection, home: Path) -> sqlite3.Connection:
    """Open a copy that has no name when this returns.

    The system frees a file with no name when the process ends, also after
    a crash.

    Returns:
        A read-only connection that takes no lock.
    """
    copy = _copy_path(home)
    copy.unlink(missing_ok=True)  # from a process that stopped here
    live.execute("BEGIN")
    try:
        # Only a read takes the lock that keeps a commit out of the copy.
        live.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
        _clone(store.db_path(home), copy)
        uri = f"{copy.absolute().as_uri()}?mode=ro&immutable=1"
        conn = sqlite3.connect(uri, uri=True, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn
    finally:
        copy.unlink(missing_ok=True)
        live.execute("ROLLBACK")


@contextlib.contextmanager
def private_copy(
    live: sqlite3.Connection, home: Path
) -> Generator[sqlite3.Connection]:
    """Yield a copy of the store that no other process can open.

    Args:
        live: Read-only connection to the store, with no open transaction.
        home: Data directory.

    Yields:
        A read-only connection to the copy.

    Raises:
        NotCheckedError: If there is no copy, also for a store that is not
            in ``delete`` journal mode, or if an erase or scrub started
            while the copy was open.
        sqlite3.OperationalError: From the caller's own reads.
    """
    with contextlib.ExitStack() as stack:
        try:
            mode = live.execute("PRAGMA journal_mode").fetchone()[0]
            if mode != "delete":
                # New data can be in a second file, which has no copy.
                raise NotCheckedError(f"journal mode {mode}")
            shared = os.open(home, os.O_RDONLY)
            stack.callback(os.close, shared)
            # An erase holds the writer lock from start to end, so a copy
            # never starts in the middle of one.
            with store.writer_lock(home):
                fcntl.flock(shared, fcntl.LOCK_SH)
                mark = _mark(home)
                copy = stack.enter_context(
                    contextlib.closing(_open_copy(live, home))
                )
        except (OSError, store.BusyError, sqlite3.OperationalError) as exc:
            raise NotCheckedError(
                f"no copy of the store ({type(exc).__name__})"
            ) from exc
        copy.set_progress_handler(lambda: _mark(home) != mark, _STEPS)
        try:
            yield copy
        except sqlite3.OperationalError as exc:
            if not stopped(exc):
                raise
            raise NotCheckedError("stopped before the end") from exc


def quick_check(copy: sqlite3.Connection) -> tuple[bool, str]:
    """Run the full ``quick_check`` of SQLite on a private copy.

    Args:
        copy: Connection from ``private_copy``.

    Returns:
        Whether SQLite read all of the store and found no damage, then its
        first line or the name of its error.

    Raises:
        sqlite3.DatabaseError: Only the interrupt of a check that must stop.
    """
    try:
        found = copy.execute("PRAGMA quick_check").fetchone()[0]
    except sqlite3.DatabaseError as exc:
        if stopped(exc):
            raise
        return False, exc.sqlite_errorname
    return found == "ok", found[:80]
