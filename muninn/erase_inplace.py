"""Change erased text to the scrub marker in the raw lines that stay.

A raw line with no event can repeat an erased message next to other text.
Its removal would lose the other text, and a line tombstone would cancel the
memories learned from that part of the chat. Thus the erase changes only the
erased text, and scrub records make a later read change it again.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterable

from muninn import raw_spans, scrub_spans, scrub_store
from muninn.erase_archive import Erased, Thread, bare_lines, family
from muninn.erase_target import Change, Content

__all__ = ["apply_changes", "erased_content", "plan_changes"]


def plan_changes(
    conn: sqlite3.Connection,
    content: Iterable[Content],
    *,
    events: Collection[int] = (),
    lines: Collection[tuple[int, int]] = (),
    sources: Collection[int] = (),
) -> list[Change]:
    """Find the erased text in the lines that stay.

    The search covers the thread of each erased text and its fork family.

    Args:
        conn: Any connection to the store.
        content: The erased texts.
        events: Ids of events that the erase removes later.
        lines: The (source id, line) pairs that the erase removes later.
        sources: Ids of sources that the erase removes later.

    Returns:
        One change for each line.
    """
    threads: dict[Thread, set[str]] = {}
    for provider, thread, _, text, origin in content:
        threads.setdefault((provider, origin, thread), set()).add(text)
    texts: dict[int, set[str]] = {}
    for key, found in threads.items():
        for source in family(conn, key):
            if source not in sources:
                texts.setdefault(source, set()).update(found)
    gone_events, gone_lines = set(events), set(lines)
    changes: list[Change] = []
    for source, found in texts.items():
        erased = Erased(conn, source, found, gone_events)
        if not erased.texts:
            continue
        for line, _, body in bare_lines(conn, source, erased):
            if (source, line) not in gone_lines:
                spans = raw_spans.in_line(
                    scrub_spans.decode(body), erased.spans
                )
                if spans:
                    changes.append((source, line, tuple(spans)))
    return changes


def apply_changes(
    conn: sqlite3.Connection, changes: Iterable[Change], *, record: bool = True
) -> None:
    """Change the planned lines inside the caller's transaction.

    Args:
        conn: Writer connection.
        changes: The changes from ``plan_changes``.
        record: False writes no scrub record. A record holds the hash of the
            erased text, and a bundle must not tell what was removed.
    """
    for source, line, spans in changes:
        scrub_store.scrub_line(conn, source, line, list(spans), record=record)


def erased_content(
    conn: sqlite3.Connection, events: Iterable[int], sources: Collection[int]
) -> list[Content]:
    """Read the texts of events before a replayed erase removes them.

    Args:
        conn: Any connection to the store.
        events: Ids of the events that go.
        sources: Ids of the sources that go. Their texts are not needed.

    Returns:
        The erased texts of the sources that stay.
    """
    found: list[Content] = []
    for ident in events:
        row = conn.execute(
            "SELECT s.id, s.provider, s.thread_id, e.role, e.text, s.origin"
            " FROM event e JOIN source s ON s.id = e.source_id"
            " WHERE e.id = ?",
            (ident,),
        ).fetchone()
        if row[0] not in sources:
            found.append((row[1], row[2], row[3], row[4], row[5]))
    return found
