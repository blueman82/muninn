"""The record that no erased text is in empty space of the store file.

Each change that removes text, and each import, removes the record first.
Only a complete VACUUM writes it, because the check of an erase looks for a
sample. Without the record, the poller does a VACUUM. A store of an earlier
version has no record, so the poller also does one for it.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

from muninn import platform_io
from muninn.file_sync import sync_fd, sync_path

__all__ = ["CLEAN_FILE", "forget_clean", "mark_clean"]

CLEAN_FILE = "erase.clean"


def mark_clean(home: Path) -> None:
    """Record that no erased text is in empty space of the store file.

    The VACUUM before it is complete, so a failure raises nothing. It leaves
    the record absent, which only causes one more VACUUM.

    Args:
        home: Data directory.
    """
    path = home / CLEAN_FILE
    with contextlib.suppress(OSError):
        fd = platform_io.open_private(path, os.O_WRONLY | os.O_CREAT)
        try:
            sync_fd(fd)
        finally:
            os.close(fd)
        sync_path(home)


def forget_clean(home: Path) -> None:
    """Record that the store file can hold erased text in empty space.

    Args:
        home: Data directory.
    """
    path = home / CLEAN_FILE
    if os.path.lexists(path):
        path.unlink()
        sync_path(home)
