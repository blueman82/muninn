"""muninn erase --origin: remove everything that one origin brought in.

The origin of imported data is the id of the store it came from. This
removes the sources and their events, texts and archived lines, the
tombstones and scrub records of the origin, its journal lines, its
knowledge and the stub review rows of that knowledge, and the origin row.
A later merge of the same bundle adds the data again.
"""

from __future__ import annotations

import sqlite3
from contextlib import ExitStack, closing, suppress
from pathlib import Path

from muninn import erase_origin_journal, store, store_text
from muninn.origin import LOCAL, SEPARATOR
from muninn.store_maint import maintenance_connection

__all__ = ["OriginError", "run_erase_origin"]

_STUBS = ("review_request", "review_evidence")
_VERSIONED = ("knowledge_support", "knowledge_claim")


class OriginError(ValueError):
    """The origin cannot be erased; the message is the error code."""


def _tail(origin: str) -> str:
    """Return the end that an id of this origin has."""
    return f"{SEPARATOR}{origin}"


def _count(conn: sqlite3.Connection, sql: str, origin: str) -> int:
    """Run one count query that takes the origin as its only value."""
    return int(conn.execute(sql, (origin,)).fetchone()[0])


def _counts(
    conn: sqlite3.Connection, home: Path, origin: str
) -> dict[str, int]:
    """Count what an erase of the origin removes."""
    end = _tail(origin)
    return {
        "sources": _count(
            conn, "SELECT count(*) FROM source WHERE origin = ?", origin
        ),
        "events": _count(
            conn,
            "SELECT count(*) FROM event_row e JOIN source s"
            " ON s.id = e.source_id WHERE s.origin = ?",
            origin,
        ),
        "tombstones": _count(
            conn, "SELECT count(*) FROM tombstone WHERE origin = ?", origin
        ),
        "journal_lines": erase_origin_journal.count_lines(home, origin),
        "scrub_records": _count(
            conn, "SELECT count(*) FROM scrub_record WHERE origin = ?", origin
        ),
        "knowledge": int(
            conn.execute(
                "SELECT count(*) FROM knowledge WHERE"
                " substr(id, -length(?)) = ?",
                (end, end),
            ).fetchone()[0]
        ),
    }


def _known(conn: sqlite3.Connection, origin: str) -> bool:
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


def _delete_knowledge(conn: sqlite3.Connection, origin: str) -> None:
    """Delete the knowledge of the origin and the stub review rows."""
    end = _tail(origin)
    ids = "SELECT id FROM knowledge WHERE substr(id, -length(?1)) = ?1"
    conn.execute(
        f"DELETE FROM knowledge_fts WHERE knowledge_id IN ({ids})", (end,)
    )
    for table in _VERSIONED:
        conn.execute(
            f"DELETE FROM {table} WHERE knowledge_id IN ({ids})", (end,)
        )
    conn.execute(
        f"DELETE FROM knowledge_version WHERE knowledge_id IN ({ids})", (end,)
    )
    conn.execute(f"DELETE FROM knowledge WHERE id IN ({ids})", (end,))
    stub = "substr(request_id, -length(?1)) = ?1"
    conn.execute(f"DELETE FROM review_input WHERE {stub}", (end,))
    stub = "substr(evidence_id, -length(?1)) = ?1"
    conn.execute(f"DELETE FROM review_input WHERE {stub}", (end,))
    for table in _STUBS:
        conn.execute(
            f"DELETE FROM {table} WHERE substr(id, -length(?1)) = ?1", (end,)
        )


def _delete(conn: sqlite3.Connection, origin: str) -> None:
    """Delete the data of the origin inside the caller's transaction."""
    for (ident,) in conn.execute(
        "SELECT id FROM source WHERE origin = ?", (origin,)
    ).fetchall():
        store_text.clear_source(conn, ident)
    # source_issue, usage and raw_backfill rows go with their source.
    conn.execute("DELETE FROM source WHERE origin = ?", (origin,))
    conn.execute("DELETE FROM tombstone WHERE origin = ?", (origin,))
    conn.execute("DELETE FROM scrub_record WHERE origin = ?", (origin,))
    _delete_knowledge(conn, origin)
    conn.execute("DELETE FROM origin WHERE id = ?", (origin,))


def _apply(
    conn: sqlite3.Connection, home: Path, origin: str
) -> dict[str, int]:
    """Count, delete in one transaction, then rewrite the journal."""
    out = _counts(conn, home, origin)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _delete(conn, origin)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            with suppress(BaseException):
                conn.execute("ROLLBACK")
        raise
    # The journal goes after the commit, so a crash leaves intent behind
    # rather than losing it; a later replay only adds back tombstones.
    erase_origin_journal.drop_lines(home, origin)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return out


def run_erase_origin(
    home: Path,
    origin: str,
    *,
    yes: bool,
    wait_s: float = 15.0,
) -> dict[str, object]:
    """Report or remove all data of one origin.

    Args:
        home: Data directory.
        origin: The origin id.
        yes: Remove the data; without it nothing changes.
        wait_s: Budget for the writer lock.

    Returns:
        Counts only: ``dry_run`` and the number of sources, events,
        tombstones, journal lines, scrub records and knowledge entries.

    Raises:
        OriginError: ``origin_local`` for the local origin, ``origin_unknown``
            for an origin with no row and no data.
    """
    if origin == LOCAL:
        raise OriginError("origin_local")
    with ExitStack() as resources:
        if yes:
            conn = resources.enter_context(
                maintenance_connection(home, wait_s=wait_s)
            )
        else:
            if not store.db_path(home).is_file():
                raise OriginError("origin_unknown")
            conn = resources.enter_context(
                closing(store.connect_ro(store.db_path(home)))
            )
        if not _known(conn, origin):
            raise OriginError("origin_unknown")
        counts = (
            _apply(conn, home, origin) if yes else _counts(conn, home, origin)
        )
    return {"mode": "origin", "dry_run": not yes, **counts}
