"""Resolve ``--origin``, session ids and the keep selectors of an erase.

A keep selector names whole sessions to keep (ADR 0034). The erase removes
each other session. A session has the key (origin, session root).
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path

from muninn.origin import LOCAL, join, split
from muninn.query.answers import BadArgumentError
from muninn.query.filters import resolve_session

__all__ = [
    "KEEP_MATCH_MIN",
    "NO_KEEP",
    "NO_STORED_SESSION",
    "SHORT_ID_MIN",
    "Keep",
    "SelectError",
    "SessionKey",
    "find_session",
    "kept_sessions",
    "known_origin",
    "resolve_keep",
    "resolve_origin",
    "session_known",
    "sessions_of",
    "tail_origin",
]

KEEP_MATCH_MIN = 4  # a 1-3 character match would keep nearly everything
# The length of the session id that ``muninn search`` shows.
SHORT_ID_MIN = 8
NO_STORED_SESSION = "no_stored_session"
# Stored session ids are lowercase UUIDs, so an uppercase id is not full.
_FULL_ID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
_KEEP_CODES = {
    "ambiguous_session": "keep_session_ambiguous",
    "unknown_session": "keep_session_unknown",
}

type SessionKey = tuple[str, str]


class SelectError(ValueError):
    """A selector is wrong, and the message is the error code.

    Attributes:
        matches: The full session ids that an ambiguous short id fits.
    """

    def __init__(self, code: str, matches: list[str] | None = None) -> None:
        """Keep the error code and the ids that a short id fits.

        Args:
            code: The error code.
            matches: The sorted full ids, for an ambiguous short id.
        """
        super().__init__(code)
        self.matches = [] if matches is None else matches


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


def _stored(conn: sqlite3.Connection, owner: str, root: str) -> bool:
    """Tell whether a source row has this session root and origin."""
    row = conn.execute(
        "SELECT 1 FROM source WHERE origin = ? AND session_root = ? LIMIT 1",
        (owner, root),
    ).fetchone()
    return row is not None


def _prefix_matches(
    conn: sqlite3.Connection, owner: str, root: str
) -> list[str]:
    """Return each full session id of one origin that starts with root."""
    rows = conn.execute(
        "SELECT DISTINCT session_root FROM source WHERE origin = ?"
        " AND substr(session_root, 1, ?) = ? ORDER BY session_root",
        (owner, len(root), root),
    )
    return [join(row[0], owner) for row in rows]


def find_session(
    conn: sqlite3.Connection, given: str, origin: str | None, *, strict: bool
) -> SessionKey:
    """Find the session that a full or short session id names.

    A full id has the shape of ``_FULL_ID``. This function gives it back
    with no check of the store. A different id names itself if a check
    of the store finds it. Any other id is a short id. The lookup of
    ``muninn session`` reads it as a prefix.

    Args:
        conn: A connection to the store.
        given: A session id or a prefix, with or without an ``@ORIGIN`` end.
        origin: The origin id of ``--origin``, if given.
        strict: Refuse a short id that is too short or fits no stored
            session. Without ``strict``, such a short id names itself.
            ``strict`` has no effect on a full id. It also has no effect
            on an id that the check of the store finds.

    Returns:
        The (origin, session root) pair.

    Raises:
        SelectError: ``origin_mismatch``, ``ambiguous_session`` with the
            ids in ``matches``, and with ``strict`` also
            ``session_id_too_short`` or ``unknown_session``.
    """
    root, owner = tail_origin(given, origin)
    if _FULL_ID.fullmatch(root) or _stored(conn, owner, root):
        return owner, root
    if len(root) < SHORT_ID_MIN:
        if strict:
            raise SelectError("session_id_too_short")
        return owner, root
    try:
        found, _ = resolve_session(conn, join(root, owner))
    except BadArgumentError as err:
        if str(err) == "ambiguous_session":
            matches = _prefix_matches(conn, owner, root)
            raise SelectError("ambiguous_session", matches) from err
        if strict:
            raise SelectError("unknown_session") from err
        return owner, root
    return owner, found


def session_known(conn: sqlite3.Connection, session: str) -> bool:
    """Tell whether a source row or a tombstone has this full session id.

    Args:
        conn: A connection to the store.
        session: The session id, with the ``@ORIGIN`` end of imported data.

    Returns:
        True if the store holds the session or a tombstone of it.
    """
    root, owner = split(session)
    row = conn.execute(
        "SELECT 1 FROM tombstone WHERE origin = ? AND session_root = ?"
        " LIMIT 1",
        (owner, root),
    ).fetchone()
    return row is not None or _stored(conn, owner, root)


def resolve_keep(
    conn: sqlite3.Connection, keep: Keep, origin: str | None
) -> Keep:
    """Replace each ``--keep-session`` id with the full id that it names.

    Args:
        conn: A connection to the store.
        keep: The keep selectors.
        origin: The origin id of ``--origin``, if given.

    Returns:
        The keep selectors with the sorted full session ids.

    Raises:
        SelectError: ``session_id_too_short``, ``keep_session_unknown`` or
            ``keep_session_ambiguous`` with the ids in ``matches``.
    """
    named: list[str] = []
    for ident in keep.sessions:
        try:
            owner, root = find_session(conn, ident, origin, strict=True)
        except SelectError as err:
            code = _KEEP_CODES.get(str(err))
            if code is None:
                raise
            raise SelectError(code, err.matches) from err
        named.append(join(root, owner))
    return replace(keep, sessions=tuple(sorted(named)))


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
