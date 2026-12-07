"""Readers of the exporter: log tails, ``install.log`` and the heartbeat.

The readers open plain files only. They take no lock and open no store,
so a scrape or a collect cannot delay a poller pass.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import cast

__all__ = ["LogTail", "newest_install", "number", "parse"]

# One installer run writes at most a few dozen short lines. Thus the
# newest step is always in this tail.
INSTALL_TAIL_BYTES = 64 * 1024

type Record = dict[str, object]


def number(found: object) -> float | None:
    """Return a JSON number as a float.

    Args:
        found: A value from a parsed log line.

    Returns:
        The float, or None for a bool, a text or no value.
    """
    if isinstance(found, bool) or not isinstance(found, (int, float)):
        return None
    return float(found)


def parse(raw: bytes) -> Record | None:
    """Parse one log line.

    Args:
        raw: The bytes of one line, without the newline.

    Returns:
        The JSON object, or None when the line is not an object.
    """
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    # json.loads gives Any. JSON object keys are always strings.
    return cast("Record", data) if isinstance(data, dict) else None


def _identity(path: Path) -> tuple[int, int] | None:
    """Return the device and inode of a file.

    Args:
        path: The file.

    Returns:
        The pair, or None when the file is not there.
    """
    try:
        found = path.stat()
    except OSError:
        return None
    return found.st_dev, found.st_ino


def _read_from(path: Path, offset: int) -> bytes:
    """Read a file from an offset to its end.

    Args:
        path: The file.
        offset: The first byte to read.

    Returns:
        The bytes, or no bytes when the file is not there.
    """
    try:
        with path.open("rb") as handle:
            handle.seek(offset)
            return handle.read()
    except OSError:
        return b""


class LogTail:
    """Give the complete lines that a rolling log gets after a start point.

    The log rolls to the same name with ``.1``. After a roll, the reader
    reads the rest of the old file from that name. Then it reads the new
    file from its start. Thus each line counts one time.
    """

    def __init__(self, path: Path) -> None:
        """Note the end of the log, so that older lines do not count.

        Args:
            path: The log file.
        """
        self.path = path
        self.rolled = path.with_name(path.name + ".1")
        self.identity: tuple[int, int] | None = _identity(path)
        self.offset = self._size()
        self.partial = b""

    def _take(self, data: bytes) -> Iterator[Record]:
        """Split new bytes into lines and keep a part line for later.

        Args:
            data: The bytes after the offset.

        Yields:
            Each complete line that is a JSON object.
        """
        self.offset += len(data)
        *lines, self.partial = (self.partial + data).split(b"\n")
        for raw in lines:
            record = parse(raw)
            if record is not None:
                yield record

    def lines(self) -> Iterator[Record]:
        """Read the lines that came since the last read.

        Yields:
            Each new complete line that is a JSON object.
        """
        now = _identity(self.path)
        if now != self.identity:
            if self.identity and _identity(self.rolled) == self.identity:
                yield from self._take(_read_from(self.rolled, self.offset))
            self.identity, self.offset, self.partial = now, 0, b""
        if now is None:
            return
        data = _read_from(self.path, self.offset)
        if not data and self.offset > self._size():
            # A log that got shorter in place starts again.
            self.offset, self.partial = 0, b""
            data = _read_from(self.path, 0)
        yield from self._take(data)

    def _size(self) -> int:
        """Return the size of the log.

        Returns:
            The size in bytes, or 0 when the file is not there.
        """
        try:
            return self.path.stat().st_size
        except OSError:
            return 0


def newest_install(lib: Path) -> float | None:
    """Find the newest step time in the tail of ``install.log``.

    Args:
        lib: The folder of ``install.log``.

    Returns:
        The newest ``at``, or None when no line has one.
    """
    path = lib / "install.log"
    try:
        with path.open("rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            handle.seek(max(0, size - INSTALL_TAIL_BYTES))
            data = handle.read()
    except OSError:
        return None
    found = [
        number(record.get("at"))
        for record in map(parse, data.split(b"\n"))
        if record is not None
    ]
    stamps = [at for at in found if at is not None]
    return max(stamps) if stamps else None
