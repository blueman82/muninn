"""Refuse an erase or a scrub that a long read stops, and change nothing.

An open read keeps a commit out. The answer is then ``busy``, so that the
person knows that the text is still in the store.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from muninn import platform_io, store
from muninn.file_sync import sync_fd, sync_path
from muninn.review_db import is_contention
from muninn.store_mark import forget_clean
from muninn.tombstone_names import TOMBSTONE_FILE

__all__ = ["BUSY", "refuse_if_read", "take_back_if_read"]

BUSY = {
    "error": "busy",
    "note": "this run changed nothing and recorded nothing: run it again",
}
_RECORDED = (
    "text not erased, but the erase can be recorded: run it again to end it"
)


@contextmanager
def refuse_if_read() -> Generator[None]:
    """Turn SQLite contention in the body into a busy refusal.

    The body must leave the store unchanged when it fails.

    Yields:
        Nothing.

    Raises:
        store.BusyError: If a read of another process stops the body.
        sqlite3.OperationalError: Each other failure of the body.
    """
    try:
        yield
    except sqlite3.OperationalError as exc:
        if not is_contention(exc):
            raise
        raise store.BusyError("a read is active") from exc


@contextmanager
def take_back_if_read(home: Path) -> Generator[None]:
    """Remove the tombstones that the body recorded if a read stops it.

    The caller holds the writer lock, so no other process adds a line. Each
    other failure keeps the lines, because a later replay must complete the
    erase.

    Args:
        home: Data directory.

    Yields:
        Nothing.

    Raises:
        store.BusyError: If a read of another process stops the body.
        store.StoreUnavailableError: If the lines cannot be removed.
    """
    forget_clean(home)
    path = home / TOMBSTONE_FILE
    size = path.stat().st_size if path.exists() else None
    try:
        with refuse_if_read():
            yield
    except store.BusyError:
        try:
            if size is None:
                path.unlink(missing_ok=True)
                sync_path(home)
            else:
                fd = platform_io.open_private(path, os.O_WRONLY)
                try:
                    os.ftruncate(fd, size)
                    sync_fd(fd)
                finally:
                    os.close(fd)
        except OSError as exc:
            raise store.StoreUnavailableError(_RECORDED) from exc
        raise
