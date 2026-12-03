"""Archive the old lines of a source that a migration left unarchived.

The migration reads no transcript, so the first append pass of each active
source archives its lines up to the cursor. The plan already checked the
first line hash and the anchor, so the file still holds those lines.
"""

from __future__ import annotations

import sqlite3

from muninn import classify, store_text
from muninn.ingest_lines import lines
from muninn.ingest_model import PROVIDER, Work
from muninn.platform_io import open_regular
from muninn.tombstone_key import key_for
from muninn.tombstones import erased_ancestor_lines, erased_events


def pending(conn: sqlite3.Connection, source_id: int) -> bool:
    """Tell whether a source still has old lines to archive.

    Args:
        conn: Any connection to the store.
        source_id: The source row id.

    Returns:
        True until the backfill of the source is done.
    """
    return (
        conn.execute(
            "SELECT 1 FROM raw_backfill WHERE source_id = ?", (source_id,)
        ).fetchone()
        is not None
    )


def _event_hashes(
    conn: sqlite3.Connection, source_id: int
) -> dict[int, set[str]]:
    """Map each line that has events to the line hashes of its events."""
    found: dict[int, set[str]] = {}
    for line, digest in conn.execute(
        "SELECT line, line_sha256 FROM event_row WHERE source_id = ?",
        (source_id,),
    ):
        found.setdefault(line, set()).add(digest)
    return found


def _replays_erased(conn: sqlite3.Connection, w: Work) -> bool:
    """Tell whether an erase can have dropped lines of this fork."""
    provider, info = PROVIDER[w.name], w.info
    return bool(
        erased_events(conn, provider, info.thread_id, info.forked_from_id)
        or erased_ancestor_lines(
            conn, provider, info.thread_id, info.forked_from_id
        )
    )


def backfill(conn: sqlite3.Connection, w: Work, row: sqlite3.Row) -> None:
    """Archive the old lines of one source, then clear its backfill mark.

    A line with a line tombstone or a secret is not archived. A line with
    events is archived only when its hash equals the hash of its events.
    A line with no events is trusted only when no erase can have dropped
    its events.

    Args:
        conn: Writer connection inside the source's write transaction.
        w: The source file, planned in append mode.
        row: The stored source row, with its cursor.
    """
    source_id = row["id"]
    if not pending(conn, source_id):
        return
    key = key_for(conn)
    tombs = {
        (r[0], r[1])
        for r in conn.execute(
            "SELECT line, line_sha256 FROM tombstone WHERE provider = ?"
            " AND level = 'line' AND thread_id = ?",
            (PROVIDER[w.name], w.info.thread_id),
        )
    }
    events = _event_hashes(conn, source_id)
    trust_bare = not _replays_erased(conn, w)
    with open_regular(w.path, expected=w.st) as handle:
        for number, _, end, raw in lines(handle, 0, 0):
            if end > row["cursor_bytes"]:
                break
            if raw is None:
                continue
            digest = classify.record_hash(raw)
            hashes = events.get(number)
            if (number, digest) in tombs:
                continue
            if hashes is None and not trust_bare:
                continue
            if hashes is not None and hashes != {digest}:
                continue
            store_text.add_line(
                conn, key, source_id, number, raw.rstrip(b"\r\n")
            )
    conn.execute("DELETE FROM raw_backfill WHERE source_id = ?", (source_id,))
