"""Resolve ``--origin`` and the keep selectors of ``muninn erase``.

A keep selector names whole sessions to keep (ADR 0034). The erase removes
each other session. A session has the key (origin, session root).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from muninn.origin import LOCAL, split

__all__ = [
    "KEEP_MATCH_MIN",
    "NO_KEEP",
    "Keep",
    "SelectError",
    "SessionKey",
    "kept_sessions",
    "known_origin",
    "resolve_origin",
    "sessions_of",
    "tail_origin",
]

KEEP_MATCH_MIN = 4  # a 1-3 character match would keep nearly everything

type SessionKey = tuple[str, str]


class SelectError(ValueError):
    """A selector is wrong; the message is the error code."""


@dataclass(frozen=True)
class Keep:
    """The keep selectors of one call.

    Attributes:
        scopes: Scope keys or paths whose sessions stay.
        sessions: Session ids that stay.
        match: Text; each session with an event that holds it stays.
    """

    scopes: tuple[str, ...] = ()
    sessions: tuple[str, ...] = ()
    match: str | None = None

    def __bool__(self) -> bool:
        """Tell whether any keep selector is given."""
        return bool(self.scopes or self.sessions or self.match is not None)


NO_KEEP = Keep()


def known_origin(conn: sqlite3.Connection, origin: str) -> bool:
    """Tell whether the store has an origin row or data of the origin."""
    if conn.execute("SELECT 1 FROM origin WHERE id = ?", (origin,)).fetchone():
        return True
    return any(
        conn.execute(
            f"SELECT 1 FROM {table} WHERE origin = ?", (origin,)
        ).fetchone()
        is not None
        for table in ("source", "tombstone", "scrub_record")
    )


def resolve_origin(conn: sqlite3.Connection, text: str) -> str:
    """Turn the text of ``--origin`` into an origin id.

    Args:
        conn: A connection to the store.
        text: An origin id or a label. The id comes first.

    Returns:
        The origin id.

    Raises:
        SelectError: ``origin_ambiguous`` for a label of several origins,
            ``origin_unknown`` for a text that names no origin.
    """
    if known_origin(conn, text):
        return text
    found = [
        row[0]
        for row in conn.execute(
            "SELECT id FROM origin WHERE label = ?", (text,)
        )
    ]
    if len(found) > 1:
        raise SelectError("origin_ambiguous")
    if not found:
        raise SelectError("origin_unknown")
    return str(found[0])


def tail_origin(session: str, origin: str | None) -> tuple[str, str]:
    """Combine the ``@ORIGIN`` end of an id with ``--origin``.

    Args:
        session: A session id, with or without an ``@ORIGIN`` end.
        origin: The origin id of ``--origin``, if given.

    Returns:
        The id without its end, and the origin that it names.

    Raises:
        SelectError: ``origin_mismatch`` if the end differs from ``origin``.
    """
    root, end = split(session)
    if origin is None:
        return root, end
    if end != LOCAL and end != origin:
        raise SelectError("origin_mismatch")
    return root, origin


def sessions_of(
    conn: sqlite3.Connection, origin: str | None
) -> set[SessionKey]:
    """Return each session of the store, or of one origin.

    Args:
        conn: A connection to the store.
        origin: The origin id, or None for all origins.

    Returns:
        The (origin, session root) pairs.
    """
    rows = conn.execute(
        "SELECT DISTINCT origin, session_root FROM source"
        " WHERE ?1 IS NULL OR origin = ?1",
        (origin,),
    )
    return {(row[0], row[1]) for row in rows}


def _scope_sessions(
    conn: sqlite3.Connection, names: tuple[str, ...], origin: str | None
) -> set[SessionKey]:
    """Return the sessions with an event in one of the named scopes."""
    spellings = {
        spelling
        for name in names
        for spelling in (name, str(Path(name).expanduser().resolve()))
    }
    marks = ",".join("?" * len(spellings))
    ids = [
        row[0]
        for row in conn.execute(
            f"SELECT id FROM scope WHERE key IN ({marks})"
            f" UNION SELECT scope_id FROM scope_path WHERE cwd IN ({marks})",
            (*spellings, *spellings),
        )
    ]
    if not ids:
        raise SelectError("keep_scope_unknown")
    rows = conn.execute(
        "SELECT DISTINCT s.origin, s.session_root FROM event_row e"
        " JOIN source s ON s.id = e.source_id"
        f" WHERE e.scope_id IN ({','.join('?' * len(ids))})"
        " AND (? IS NULL OR s.origin = ?)",
        (*ids, origin, origin),
    )
    return {(row[0], row[1]) for row in rows}


def _named_sessions(
    conn: sqlite3.Connection, ids: tuple[str, ...], origin: str | None
) -> set[SessionKey]:
    """Return the sessions that ``--keep-session`` names, or refuse."""
    found: set[SessionKey] = set()
    for ident in ids:
        root, owner = tail_origin(ident, origin)
        if (owner, root) not in sessions_of(conn, owner):
            raise SelectError("keep_session_unknown")
        found.add((owner, root))
    return found


def _match_sessions(
    conn: sqlite3.Connection, text: str, origin: str | None
) -> set[SessionKey]:
    """Return the sessions with an event whose text holds ``text``."""
    if len(text.strip()) < KEEP_MATCH_MIN:
        raise SelectError("keep_match_short")
    rows = conn.execute(
        "SELECT DISTINCT s.origin, s.session_root FROM event e"
        " JOIN source s ON s.id = e.source_id"
        " WHERE instr(e.text, ?) > 0 AND (? IS NULL OR s.origin = ?)",
        (text, origin, origin),
    )
    return {(row[0], row[1]) for row in rows}


def kept_sessions(
    conn: sqlite3.Connection, keep: Keep, origin: str | None
) -> set[SessionKey]:
    """Return the union of the sessions that the keep selectors name.

    Args:
        conn: A connection to the store.
        keep: The keep selectors.
        origin: The origin id that limits the sessions, or None.

    Returns:
        The sessions to keep.

    Raises:
        SelectError: ``keep_scope_unknown``, ``keep_session_unknown``,
            ``keep_match_short`` or ``keep_nothing``.
    """
    kept: set[SessionKey] = set()
    if keep.scopes:
        kept |= _scope_sessions(conn, keep.scopes, origin)
    kept |= _named_sessions(conn, keep.sessions, origin)
    if keep.match is not None:
        kept |= _match_sessions(conn, keep.match, origin)
    if not kept:
        raise SelectError("keep_nothing")
    return kept
