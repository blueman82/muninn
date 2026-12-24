"""Find the raw lines that repeat an erased message without an event.

A provider can write one message in two or more transcript lines, and only
one of them becomes an event. The archive keeps the other lines, so an erase
of the event must also remove them.
"""

from __future__ import annotations

import json
import sqlite3
import zlib
from collections.abc import Iterator
from typing import cast

from muninn import store_text
from muninn.erase_archive import TEXT_FIELDS
from muninn.erase_family import related_sources
from muninn.erase_line_selection import add_line
from muninn.erase_target import Target

# A later full read takes the thread class, the fork limit and the folder
# from these records, so an erase cannot drop them.
_STATE_RECORDS = ("session_meta", "turn_context")


def _values(value: object, field: str = "") -> Iterator[tuple[bool, str]]:
    """Yield the texts of a JSON value, and if a text field holds each one.

    A text with a space in a different field, and all input of a tool, can
    be the only record of that text. Names, ids and paths are not yielded.
    """
    if isinstance(value, str):
        if value.strip() and (
            field in TEXT_FIELDS or field == "input" or " " in value
        ):
            yield field in TEXT_FIELDS, value
    elif isinstance(value, dict):
        for name, item in cast("dict[str, object]", value).items():
            yield from _values(item, "input" if field == "input" else name)
    elif isinstance(value, list):
        for item in cast("list[object]", value):
            yield from _values(item, field)


def _repeats(body: bytes, texts: set[str]) -> bool:
    """Tell whether all message text of a raw line is erased text.

    A line that also holds other text can be the only record of that text.
    A ``lastPrompt`` is other text: Claude repeats that line in many parts of
    a chat, and a removed line cancels the memories learned from its part.

    Returns:
        True if the line has message text and no other text.
    """
    try:
        record: object = json.loads(body)
    except ValueError:
        return False
    if isinstance(record, dict):
        fields = cast("dict[str, object]", record)
        if fields.get("type") in _STATE_RECORDS:
            return False
        record = fields
    found = list(_values(record))
    return any(message for message, _ in found) and all(
        text in texts for _, text in found
    )


def _still_events(
    conn: sqlite3.Connection, gone: set[int], source_id: int, texts: set[str]
) -> set[str]:
    """Return the texts that an event that stays in the thread also has."""
    return {
        text
        for text in texts
        if any(
            row[0] not in gone
            for row in conn.execute(
                "SELECT e.id FROM event_row e JOIN event_text t"
                " ON t.id = e.text_id WHERE e.source_id = ? AND t.key = ?",
                (source_id, store_text.text_key(text)),
            )
        )
    }


def collect_copies(
    conn: sqlite3.Connection, target: Target, done: dict[int, set[str]]
) -> None:
    """Add the lines with no event that hold only texts of erased lines.

    The search covers the thread of each erased line and its fork family.
    While another event of a thread keeps the same text, the copies in that
    thread stay: nothing tells which event a copy belongs to.

    Args:
        conn: Read connection.
        target: Plan to extend.
        done: The texts already searched for in each source. It grows, so
            that a repeated call reads the archive only for new texts.
    """
    rows = {
        (s["provider"], s["thread_id"], s["origin"]): s
        for s in target.touched.values()
    }
    texts: dict[tuple[str, str, str], set[str]] = {}
    for provider, thread, _, text, origin in target.content:
        if text.strip():
            texts.setdefault((provider, thread, origin), set()).add(text)
    members: dict[int, sqlite3.Row] = {}
    wanted: dict[int, set[str]] = {}
    for key, found in texts.items():
        for member in [rows[key], *related_sources(conn, rows[key])[0]]:
            members[member["id"]] = member
            wanted.setdefault(member["id"], set()).update(found)
    gone = set(target.events)
    for ident, found in wanted.items():
        if ident in target.sources:
            continue
        new = found - done.setdefault(ident, set())
        new -= _still_events(conn, gone, ident, new)
        if new:
            done[ident] |= new
            for line in _copy_lines(conn, ident, done[ident]):
                add_line(conn, target, members[ident], line, copies=False)


def _copy_lines(
    conn: sqlite3.Connection, source_id: int, texts: set[str]
) -> list[int]:
    """Return the lines of one source that hold only the texts, no event."""
    return [
        line
        for line, packed in conn.execute(
            "SELECT l.line, r.body FROM source_line l JOIN raw_line r"
            " ON r.id = l.raw_id WHERE l.source_id = ? AND NOT EXISTS"
            " (SELECT 1 FROM event_row e WHERE e.source_id = l.source_id"
            " AND e.line = l.line) ORDER BY l.line",
            (source_id,),
        )
        if _repeats(zlib.decompress(packed), texts)
    ]
