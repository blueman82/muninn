"""Read the origins of the store: their labels and what each one holds."""

from __future__ import annotations

import sqlite3
from typing import Any

from muninn import origin as oid

__all__ = ["knowledge_counts", "labels", "listing"]


def labels(conn: sqlite3.Connection) -> dict[str, str]:
    """Return the label of each origin that the store knows.

    Args:
        conn: A store connection.

    Returns:
        Origin id to label. ``local`` is always present.
    """
    found = {
        str(row[0]): str(row[1])
        for row in conn.execute("SELECT id, label FROM origin")
    }
    found.setdefault(oid.LOCAL, oid.LOCAL)
    return found


def knowledge_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Count the knowledge entries of each origin.

    Args:
        conn: A store connection.

    Returns:
        Origin id to the number of knowledge rows of that origin.
    """
    counts: dict[str, int] = {}
    for row in conn.execute("SELECT id FROM knowledge"):
        origin = oid.of_id(str(row[0]))
        counts[origin] = counts.get(origin, 0) + 1
    return counts


def listing(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return the origins with their label, events and knowledge counts.

    Args:
        conn: A store connection.

    Returns:
        ``{"origins": [...]}`` with ``local`` first, then each other origin
        sorted by id.
    """
    names = labels(conn)
    events = {
        str(row[0]): int(row[1])
        for row in conn.execute(
            "SELECT s.origin, count(*) FROM event_row e"
            " JOIN source s ON s.id = e.source_id GROUP BY s.origin"
        )
    }
    knowledge = knowledge_counts(conn)
    order = [oid.LOCAL, *sorted(set(names) - {oid.LOCAL})]
    return {
        "origins": [
            {
                "origin": name,
                "label": names[name],
                "events": events.get(name, 0),
                "knowledge": knowledge.get(name, 0),
            }
            for name in order
        ]
    }
