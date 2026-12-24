"""Find the archived raw lines that an erase should not leave behind.

A raw line is kept if a source has it and no tombstone names it. A line with
no event that holds an erased text belongs to no kept message.
"""

from __future__ import annotations

import json
import sqlite3
import zlib
from collections.abc import Collection, Iterable, Iterator
from functools import cached_property
from typing import cast

from muninn import raw_spans, store_text
from muninn.raw_spans import (
    LAST_PROMPT,
    MIN_PART,
    flat,
    prompt_labels,
    uncut,
)
from muninn.scrub_spans import SCRUBBED, Span

# The fields that hold message text. A short message can equal a field such
# as a branch name or a type, and that field is not a copy of it.
TEXT_FIELDS = frozenset(
    {
        "cmd",
        "command",
        "content",
        "last_agent_message",
        "message",
        "originalFile",
        "output",
        "stdout",
        "text",
        "thinking",
    }
)
# Names and paths, not messages. An erased output can equal one of them.
_NAME_FIELDS = frozenset(
    {"cwd", "filePath", "file_path", "gitBranch", "path", "workdir"}
)
# Threads that a fork link connects, in the two directions.
_FAMILY = (
    "WITH RECURSIVE family(id, thread, parent) AS ("
    " SELECT id, thread_id, forked_from_id FROM source"
    "  WHERE provider = :provider AND origin = :origin AND thread_id = :thread"
    " UNION SELECT s.id, s.thread_id, s.forked_from_id FROM source s"
    "  JOIN family f ON s.forked_from_id = f.thread OR s.thread_id = f.parent"
    "  WHERE s.provider = :provider AND s.origin = :origin)"
    " SELECT id FROM family"
)
_NAMED_LINES = (
    "SELECT l.raw_id, l.source_id, l.line FROM tombstone t JOIN source s"
    " ON s.provider = t.provider AND s.origin = t.origin"
    " AND (t.level = 'session' AND s.session_root = t.session_root"
    " OR t.level != 'session' AND s.thread_id = t.thread_id)"
    " JOIN source_line l ON l.source_id = s.id"
    " AND (t.level != 'line' OR l.line = t.line)"
)

type Thread = tuple[str, str, str]


def values(value: object, field: str = "") -> Iterator[tuple[str, str]]:
    """Yield the field name and the text of each JSON string value."""
    if isinstance(value, str):
        yield field, value
    elif isinstance(value, dict):
        for name, item in cast("dict[str, object]", value).items():
            yield from values(item, name)
    elif isinstance(value, list):
        for item in cast("list[object]", value):
            yield from values(item, field)


def message_field(field: str, value: str) -> bool:
    """Tell whether a JSON value can be a message, not a name or a type."""
    return field not in _NAME_FIELDS and (
        field in TEXT_FIELDS
        or field == LAST_PROMPT
        or len(value) >= MIN_PART
        or len(value.split()) > 1
    )


class Erased:
    """The erased texts that no event of one source still has.

    Attributes:
        texts: The full texts.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        source: int,
        texts: Iterable[str],
        gone: Collection[int] = (),
    ) -> None:
        """Drop each text that an event that stays also has.

        Args:
            conn: Any connection to the store.
            source: The source to look at.
            texts: The erased texts.
            gone: Ids of events that the erase removes later.
        """
        self._conn, self._source, self._gone = conn, source, gone
        self.texts = {
            text
            for text in texts
            if text.strip() and text != SCRUBBED and not self._has(text)
        }

    def _has(self, text: str) -> bool:
        """Tell whether an event that stays has this full text."""
        return any(
            row[0] not in self._gone
            for row in self._conn.execute(
                "SELECT e.id FROM event_row e JOIN event_text t"
                " ON t.id = e.text_id WHERE e.source_id = ? AND t.key = ?",
                (self._source, store_text.text_key(text)),
            )
        )

    @cached_property
    def _flat(self) -> set[str]:
        """The erased texts from ``flat``."""
        return {flat(text) for text in self.texts}

    @cached_property
    def _labels(self) -> set[str]:
        """The labels that Claude Code can write for the erased texts."""
        return {part for text in self.texts for part in prompt_labels(text)}

    @cached_property
    def _kept_texts(self) -> list[str]:
        """The texts of the events that stay."""
        return [
            text
            for ident, text in self._conn.execute(
                "SELECT id, text FROM event WHERE source_id = ?",
                (self._source,),
            )
            if ident not in self._gone
        ]

    @cached_property
    def _kept(self) -> set[str]:
        """The texts of the events that stay, from ``flat``."""
        return {flat(text) for text in self._kept_texts}

    def _starts_kept(self, part: str) -> bool:
        """Tell whether an event that stays starts with this text."""
        return any(text.startswith(part) for text in self._kept)

    def spans(self, field: str, value: str) -> list[Span]:
        """Find erased text in one JSON value of a line with no event.

        The value can be a full text, the start of a text or a longer text
        that quotes one. A value that is, or starts, the text of an event
        that stays is a copy of that event.

        Args:
            field: The nearest field name.
            value: The value.

        Returns:
            Spans in the value.
        """
        if field in _NAME_FIELDS:
            return []
        whole = [(0, len(value))]
        if field == LAST_PROMPT and value in self._labels:
            kept = any(value in prompt_labels(t) for t in self._kept_texts)
            return [] if kept else whole
        if value in self.texts and message_field(field, value):
            return whole
        part = flat(uncut(value))
        if len(part) < MIN_PART:
            return []
        if any(text.startswith(part) for text in self._flat):
            return [] if self._starts_kept(part) else whole
        inner = [t for t in self._flat if len(t) >= MIN_PART and t in part]
        if inner and self._starts_kept(part):
            inner = []
        return raw_spans.quotes(value, inner)

    def holds(self, body: bytes) -> bool:
        """Tell whether a raw line with no event repeats an erased text."""
        try:
            record: object = json.loads(body)
        except ValueError:
            return False
        # A short word in an unknown field is reported, but not changed.
        return any(
            self.spans(field, value)
            or (value in self.texts and field not in _NAME_FIELDS)
            for field, value in values(record)
        )


def bare_lines(
    conn: sqlite3.Connection, source: int, erased: Erased
) -> Iterator[tuple[int, int, bytes]]:
    """Yield the lines with no event that repeat an erased text.

    Args:
        conn: Any connection to the store.
        source: The source to read.
        erased: The erased texts of that source.

    Yields:
        The line number, the raw line id and the line.
    """
    for line, ident, packed in conn.execute(
        "SELECT l.line, r.id, r.body FROM source_line l JOIN raw_line r"
        " ON r.id = l.raw_id WHERE l.source_id = ?"
        " AND NOT EXISTS (SELECT 1 FROM event_row e"
        " WHERE e.source_id = l.source_id AND e.line = l.line)"
        " ORDER BY l.line",
        (source,),
    ):
        body = zlib.decompress(packed)
        if erased.holds(body):
            yield line, ident, body


def family(conn: sqlite3.Connection, thread: Thread) -> list[int]:
    """Return the ids of the sources in the fork family of a thread."""
    provider, origin, ident = thread
    names = {"provider": provider, "origin": origin, "thread": ident}
    return [row[0] for row in conn.execute(_FAMILY, names)]


def copy_lines(
    conn: sqlite3.Connection, threads: dict[Thread, set[str]]
) -> set[int]:
    """Find raw lines with no event that repeat an erased event text.

    A text that a different event of the same thread has is kept text.

    Args:
        conn: Connection after the commit.
        threads: The erased event texts of each thread that stays. The
            search covers the fork family of the thread too.

    Returns:
        The ids of the raw lines.
    """
    found: set[int] = set()
    for thread, texts in threads.items():
        for source in family(conn, thread):
            erased = Erased(conn, source, texts)
            if erased.texts:
                found.update(
                    ident for _, ident, _ in bare_lines(conn, source, erased)
                )
    return found


def unowned_lines(conn: sqlite3.Connection) -> set[int]:
    """Find raw lines that no source has, or that a tombstone names.

    Args:
        conn: Connection after the commit.

    Returns:
        The ids of the raw lines.
    """
    found = {
        row[0]
        for row in conn.execute(
            "SELECT id FROM raw_line WHERE NOT EXISTS"
            " (SELECT 1 FROM source_line l WHERE l.raw_id = raw_line.id)"
        )
    }
    named = {(r[0], r[1], r[2]) for r in conn.execute(_NAMED_LINES)}
    for ident in {row[0] for row in named}:
        users = conn.execute(
            "SELECT source_id, line FROM source_line WHERE raw_id = ?",
            (ident,),
        )
        if all((ident, r[0], r[1]) in named for r in users):
            found.add(ident)
    return found


def other_lines(conn: sqlite3.Connection, origin: str) -> set[int]:
    """Return the raw lines that a source of a different origin has.

    Args:
        conn: Connection after the commit.
        origin: The origin to leave out.

    Returns:
        The ids of the raw lines.
    """
    return {
        row[0]
        for row in conn.execute(
            "SELECT l.raw_id FROM source_line l JOIN source s"
            " ON s.id = l.source_id WHERE s.origin != ?",
            (origin,),
        )
    }
