"""Ingest line reading: split a transcript into lines and decode them.

A line is yielded only once its newline exists, so a cursor never lands
mid-line. A line of any size is read in parts and kept whole.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import IO, cast

from muninn import classify
from muninn.ingest_model import Record

_PART = 1 << 20

__all__ = ["as_record", "decode", "lines", "read_line"]


def read_line(handle: IO[bytes]) -> bytes | None:
    """Return the next whole line with its newline, read in parts.

    A line of any size is kept whole. Each part is 1 MiB, so a long line
    costs one copy, not one copy for each read.

    Args:
        handle: A binary stream at the start of a line.

    Returns:
        The line with its newline, or None at the end of the file or at a
        line that is still being written.
    """
    parts: list[bytes] = []
    while True:
        part = handle.readline(_PART)
        if not part:
            return None
        parts.append(part)
        if part.endswith(b"\n"):
            return parts[0] if len(parts) == 1 else b"".join(parts)


def lines(
    handle: IO[bytes], offset: int, number: int
) -> Iterator[tuple[int, int, int, bytes]]:
    """Yield (line number, start, end, raw) of each whole line.

    Iteration stops before a partial tail: a line still being written is
    read once its newline exists, so the cursor never lands mid-line.
    """
    while (raw := read_line(handle)) is not None:
        number += 1
        yield number, offset, offset + len(raw), raw
        offset += len(raw)


def decode(raw: bytes) -> Record | str:
    """Return the JSON object on a line, or the issue code that rejects it."""
    try:
        record = json.loads(raw)
    except RecursionError:
        return "too_deep"
    except ValueError:  # includes invalid UTF-8
        return "invalid_json"
    # The depth check comes before the type check so a hostile deeply nested
    # array is reported as too_deep, not as not_object.
    if not classify.within_depth(record):
        return "too_deep"
    obj = as_record(record)
    return "not_object" if obj is None else obj


def as_record(value: object) -> Record | None:
    """Return ``value`` if it is a JSON object, else None."""
    if isinstance(value, dict):
        # isinstance leaves the types unknown; JSON object keys are strings.
        return cast(Record, value)
    return None
