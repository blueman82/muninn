"""Take the lines of one origin out of the tombstone journal."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import cast

from muninn import file_sync
from muninn.origin import LOCAL
from muninn.tombstone_names import TOMBSTONE_FILE

__all__ = ["count_lines", "drop_lines"]


def _origin_of(raw: bytes) -> str:
    """Return the origin of one journal line, ``local`` when it has none."""
    try:
        row: object = json.loads(raw)
    except ValueError:
        return LOCAL
    if isinstance(row, dict):
        value = cast("dict[str, object]", row).get("origin", LOCAL)
        return value if isinstance(value, str) else LOCAL
    return LOCAL


def _read(home: Path) -> list[bytes]:
    """Return the lines of the journal, each with its line end."""
    try:
        return (home / TOMBSTONE_FILE).read_bytes().splitlines(keepends=True)
    except FileNotFoundError:
        return []


def count_lines(home: Path, origin: str) -> int:
    """Count the journal lines of one origin.

    Args:
        home: Data directory.
        origin: The origin id.

    Returns:
        The number of lines that the origin owns.
    """
    return sum(1 for raw in _read(home) if _origin_of(raw) == origin)


def drop_lines(home: Path, origin: str) -> int:
    """Rewrite the journal without the lines of one origin.

    The other lines keep their bytes. The new file replaces the old one in
    one rename. A journal with no line left is removed, as it was before the
    origin was merged.

    Args:
        home: Data directory.
        origin: The origin id.

    Returns:
        The number of lines removed.
    """
    lines = _read(home)
    kept = [raw for raw in lines if _origin_of(raw) != origin]
    removed = len(lines) - len(kept)
    if not removed:
        return 0
    path = home / TOMBSTONE_FILE
    if not kept:
        path.unlink()
        file_sync.sync_path(home)
        return removed
    fd, tmp = tempfile.mkstemp(dir=home, prefix=f".{TOMBSTONE_FILE}.")
    try:
        with os.fdopen(fd, "wb") as handle:  # mkstemp files are 0600
            handle.write(b"".join(kept))
            handle.flush()
            file_sync.sync_fd(handle.fileno())
        Path(tmp).replace(path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    file_sync.sync_path(home)
    return removed
