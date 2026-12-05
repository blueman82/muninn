"""Count what an erase in a bundle removes, with SELECT queries only.

The dry run uses these counts. They equal the counts of the erase with
``--yes`` (ADR 0034). Nothing is deleted and nothing is rolled back.
"""

from __future__ import annotations

import sqlite3

from muninn.erase_bundle_plan import Plan
from muninn.erase_bundle_rows import (
    fill_plan,
    gone_knowledge,
    gone_tombstones,
)

__all__ = ["count_removed"]

_GONE = "(SELECT id FROM temp.gone_src)"


def _one(conn: sqlite3.Connection, sql: str) -> int:
    """Run a count query."""
    return int(conn.execute(sql).fetchone()[0])


def count_removed(conn: sqlite3.Connection, plan: Plan) -> dict[str, int]:
    """Count the rows that the plan removes, and the sessions that stay.

    Args:
        conn: Connection to the working copy. No row changes.
        plan: The plan.

    Returns:
        The ``removed`` counts without ``journal_lines``, and
        ``kept_sessions``.
    """
    fill_plan(conn, plan)
    sessions = "SELECT DISTINCT origin, session_root FROM source"
    kept = _one(
        conn, f"SELECT count(*) FROM ({sessions} WHERE id NOT IN {_GONE})"
    )
    total = _one(conn, f"SELECT count(*) FROM ({sessions})")
    events = _one(
        conn,
        "SELECT count(*) FROM event_row WHERE source_id IN"
        f" {_GONE} OR id IN (SELECT id FROM temp.gone_ev)",
    )
    raw = _one(conn, "SELECT count(*) FROM raw_line")
    raw_kept = _one(
        conn,
        "SELECT count(DISTINCT raw_id) FROM source_line"
        f" WHERE source_id NOT IN {_GONE} AND NOT EXISTS"
        " (SELECT 1 FROM temp.gone_line g"
        "  WHERE g.source_id = source_line.source_id"
        "  AND g.line = source_line.line)",
    )
    return {
        "sessions": total - kept,
        "sources": _one(
            conn, f"SELECT count(*) FROM source WHERE id IN {_GONE}"
        ),
        "events": events,
        "raw_lines": raw - raw_kept,
        "knowledge": len(gone_knowledge(conn, plan)),
        "tombstones": len(gone_tombstones(conn, plan)),
        "kept_sessions": kept,
    }
