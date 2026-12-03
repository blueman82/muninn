"""Keep each distinct event text and each distinct raw line one time.

A key is an HMAC-SHA256 with ``tombstone.key``, never a plain hash, so a
nobody can find a short erased text again from its key. A label in the HMAC
input keeps text keys, raw line keys and ``ev2:`` content tags apart.
"""

from __future__ import annotations

import hashlib
import hmac
import sqlite3
import zlib
from collections.abc import Iterator, Mapping
from typing import cast

from muninn import redaction

TEXT_LABEL = b"muninn-text\x00"
LINE_LABEL = b"muninn-raw-line\x00"
# The columns of an event that the caller gives, in the order of the view.
EVENT_COLUMNS = (
    "source_id",
    "line",
    "part",
    "byte_offset",
    "line_sha256",
    "seq",
    "ts",
    "role",
    "kind",
    "tag",
    "scope_id",
    "cwd",
    "parent_event_id",
    "flags",
)
_INSERT_EVENT = (
    f"INSERT INTO event_row(id, {', '.join(EVENT_COLUMNS)}, text_id)"
    f" VALUES (?, {', '.join('?' for _ in EVENT_COLUMNS)}, ?)"
)


def text_key(key: bytes, text: str) -> str:
    """Return the keyed identity of one event text.

    Args:
        key: The tombstone key of the store.
        text: The event text.

    Returns:
        The hex HMAC-SHA256 of the labelled text.
    """
    data = TEXT_LABEL + text.encode("utf-8", "surrogatepass")
    return hmac.new(key, data, hashlib.sha256).hexdigest()


def line_key(key: bytes, body: bytes) -> str:
    """Return the keyed identity of one raw line.

    Args:
        key: The tombstone key of the store.
        body: The line bytes without CR or LF.

    Returns:
        The hex HMAC-SHA256 of the labelled line.
    """
    return hmac.new(key, LINE_LABEL + body, hashlib.sha256).hexdigest()


def text_id(conn: sqlite3.Connection, key: bytes, text: str) -> int:
    """Return the id of a stored text, and store the text if it is new.

    Args:
        conn: Writer connection inside the caller's transaction.
        key: The tombstone key of the store.
        text: The event text.

    Returns:
        The ``event_text`` id.
    """
    ident = text_key(key, text)
    conn.execute(
        "INSERT OR IGNORE INTO event_text(key, text) VALUES (?, ?)",
        (ident, text),
    )
    return conn.execute(
        "SELECT id FROM event_text WHERE key = ?", (ident,)
    ).fetchone()[0]


def add_event(
    conn: sqlite3.Connection,
    key: bytes,
    event: Mapping[str, object],
    text: str,
    ident: int | None = None,
) -> int:
    """Insert one event that refers to its shared text.

    Args:
        conn: Writer connection inside the caller's transaction.
        key: The tombstone key of the store.
        event: A value for each name in ``EVENT_COLUMNS``.
        text: The event text.
        ident: The event id to keep, or None for a new id.

    Returns:
        The event id.
    """
    values = [event[name] for name in EVENT_COLUMNS]
    cursor = conn.execute(
        _INSERT_EVENT, (ident, *values, text_id(conn, key, text))
    )
    # A successful INSERT always sets lastrowid. Typeshed types it as
    # Optional because other statement kinds leave it None.
    return cast(int, cursor.lastrowid) if ident is None else ident


def has_secret(body: bytes) -> bool:
    """Tell whether redaction finds a secret anywhere in a raw line.

    Args:
        body: The line bytes.

    Returns:
        True when the archive must not keep the line.
    """
    return redaction.redact(body.decode("utf-8", "replace"))[1]


def add_line(
    conn: sqlite3.Connection,
    key: bytes,
    source_id: int,
    line: int,
    body: bytes,
) -> None:
    """Archive one raw line of a source, unless it holds a secret.

    Args:
        conn: Writer connection inside the caller's transaction.
        key: The tombstone key of the store.
        source_id: The source of the line.
        line: The 1-based line number.
        body: The line bytes without CR or LF.
    """
    if has_secret(body):
        return
    ident = line_key(key, body)
    conn.execute(
        "INSERT OR IGNORE INTO raw_line(key, body) VALUES (?, ?)",
        (ident, zlib.compress(body)),
    )
    conn.execute(
        "INSERT OR REPLACE INTO source_line(source_id, line, raw_id)"
        " SELECT ?, ?, id FROM raw_line WHERE key = ?",
        (source_id, line, ident),
    )


def archived(
    conn: sqlite3.Connection, source_id: int, line: int
) -> bytes | None:
    """Return the archived bytes of one source line.

    Args:
        conn: Any connection to the store.
        source_id: The source of the line.
        line: The 1-based line number.

    Returns:
        The line bytes without CR or LF, or None when the archive has none.
    """
    row = conn.execute(
        "SELECT r.body FROM source_line l JOIN raw_line r ON r.id = l.raw_id"
        " WHERE l.source_id = ? AND l.line = ?",
        (source_id, line),
    ).fetchone()
    return None if row is None else zlib.decompress(row[0])


def raw_lines(conn: sqlite3.Connection) -> Iterator[tuple[int, bytes]]:
    """Yield the id and the decompressed bytes of each archived line.

    Args:
        conn: Any connection to the store.

    Yields:
        The ``raw_line`` id and the line bytes.
    """
    for ident, body in conn.execute("SELECT id, body FROM raw_line"):
        yield ident, zlib.decompress(body)


def clear_source(conn: sqlite3.Connection, source_id: int) -> int:
    """Delete the events and the archived lines of one source.

    Args:
        conn: Writer connection inside the caller's transaction.
        source_id: The source to clear.

    Returns:
        The number of events removed.
    """
    conn.execute("DELETE FROM source_line WHERE source_id = ?", (source_id,))
    return conn.execute(
        "DELETE FROM event_row WHERE source_id = ?", (source_id,)
    ).rowcount


def drop_tombstoned_lines(conn: sqlite3.Connection) -> None:
    """Remove the archived copy of each line that has a line tombstone.

    Args:
        conn: Writer connection inside the caller's transaction.
    """
    conn.execute(
        "DELETE FROM source_line WHERE EXISTS (SELECT 1 FROM tombstone t"
        " JOIN source s ON s.provider = t.provider"
        " AND s.thread_id = t.thread_id WHERE t.level = 'line'"
        " AND s.id = source_line.source_id AND t.line = source_line.line)"
    )
