"""Plan the live-store erase of every session that no keep selector names."""

from __future__ import annotations

import sqlite3

from muninn.erase_select import Keep, kept_sessions, sessions_of
from muninn.erase_target import Target
from muninn.tombstone_rows import tombstone_row

__all__ = ["collect_keep"]


def collect_keep(
    conn: sqlite3.Connection, target: Target, keep: Keep, origin: str
) -> None:
    """Collect the sessions of one origin that the keep selectors leave out.

    The plan holds exactly these sessions. It does not follow fork families.
    Each session gets a session tombstone of its origin, so a later merge of
    the same bundle does not bring it back.

    Args:
        conn: Read connection.
        target: Plan to fill.
        keep: The keep selectors.
        origin: The origin id whose sessions are checked.

    Raises:
        SelectError: If a keep selector is wrong or names nothing.
    """
    target.origin = origin
    gone = sessions_of(conn, origin) - kept_sessions(conn, keep, origin)
    for _, root in sorted(gone):
        rows = conn.execute(
            "SELECT * FROM source WHERE origin = ? AND session_root = ?",
            (origin, root),
        ).fetchall()
        target.sources.update((row["id"], row) for row in rows)
        target.sessions |= {(row["provider"], root) for row in rows}
    target.touched.update(target.sources)
    target.tombstones = [
        tombstone_row(provider, "session", session_root=root, origin=origin)
        for provider, root in sorted(target.sessions)
    ]
    for source_id in target.sources:
        target.events += [
            row[0]
            for row in conn.execute(
                "SELECT id FROM event WHERE source_id = ?", (source_id,)
            )
        ]
