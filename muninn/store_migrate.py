"""Migrate a known schema-2 or schema-3 store to the current format.

The migration reads no transcript. It keeps each event id, source, scope,
tombstone and knowledge row. A schema-2 store also gets each distinct text
one time. The first ingest pass after it reads each active source again.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3

from muninn import store_text
from muninn.store_decision_schema import DECISION_V4_SQL
from muninn.store_knowledge_schema import STORE_META_SQL
from muninn.store_schema import (
    EVENT_SQL,
    SCHEMA_VERSION,
    SCRUB_SQL,
    TEXT_TABLES_SQL,
    execute_script,
)

FROM_VERSION = 2
V3_VERSION = 3
# The layout fingerprints of the schema-2 stores that the runtime made.
V2_SHAPES = frozenset(
    {
        "ec7fd6d4a91b3ac65fe10b54ecdd36372213a0427cb6cab0d4e2400f613be1e9",
        "37baee7221debd915fe5ba1ee2ba88ff3dea7f3f3a8bf6c219f5b7d6df01f06f",
        "6f6dc97dce9dd9ce09ef4429b10f7d70245826b2d4b132c28e4676e21bdf91c8",
    }
)
# The layout fingerprints of the schema-3 stores: a fresh one, and one
# migrated from each schema-2 layout.
V3_SHAPES = frozenset(
    {
        "3990c73adde8a61a8d41d38bdceb5ba2166ccb44247bbf40b55ccb86174cc15b",
        "5f04a16db8f9a795f4614b1fba15a87b3b02a0dbdba9f910fd9bf532f55aad97",
        "61a3e4b9c6bcc7d8a3326237d0844d6e23757c874a810b183784a485017521b8",
    }
)
_COLUMNS = ", ".join(store_text.EVENT_COLUMNS)
_KEY_FUNCTION = "muninn_text_key"


def fingerprint(conn: sqlite3.Connection) -> str:
    """Hash the schema text of a store.

    Args:
        conn: Any connection to the store.

    Returns:
        The hex SHA-256 of the ordered schema rows.
    """
    rows = [
        tuple(row)
        for row in conn.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_schema "
            "WHERE sql IS NOT NULL ORDER BY type,name"
        )
    ]
    encoded = json.dumps(rows, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _known(
    conn: sqlite3.Connection, version: int, shapes: frozenset[str]
) -> bool:
    """Tell whether a store has a known layout and marker of one version."""
    if conn.execute("PRAGMA user_version").fetchone()[0] != version:
        return False
    if fingerprint(conn) not in shapes:
        return False
    marker = conn.execute(
        "SELECT singleton, format, version FROM store_meta"
    ).fetchall()
    return [tuple(row) for row in marker] == [(1, "muninn-knowledge", version)]


def known_v2(conn: sqlite3.Connection) -> bool:
    """Tell whether a store has a known schema-2 layout and marker.

    Args:
        conn: Any connection to the store.

    Returns:
        True when the migration accepts the store.
    """
    return _known(conn, FROM_VERSION, V2_SHAPES)


def known_v3(conn: sqlite3.Connection) -> bool:
    """Tell whether a store has a known schema-3 layout and marker.

    Args:
        conn: Any connection to the store.

    Returns:
        True when the migration accepts the store.
    """
    return _known(conn, V3_VERSION, V3_SHAPES)


def _finish(conn: sqlite3.Connection) -> None:
    """Add the schema-4 tables and triggers and the new format marker."""
    execute_script(conn, SCRUB_SQL)
    execute_script(conn, DECISION_V4_SQL)
    # The marker CHECK names the version, so make the table again.
    conn.execute("DROP TABLE store_meta")
    execute_script(conn, STORE_META_SQL)
    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def migrate_v3(conn: sqlite3.Connection) -> None:
    """Move a known schema-3 store to the current format.

    The caller holds the open write transaction and checks the store with
    ``known_v3`` first. Only the event table changes, to allow two new
    kinds. Each event keeps its id, so the full-text index stays valid.

    Args:
        conn: Writer connection inside ``BEGIN IMMEDIATE``.
    """
    conn.execute("DROP VIEW event")
    for name in ("event_scope_ts", "event_cwd", "event_text_use"):
        conn.execute(f"DROP INDEX {name}")
    # EVENT_SQL makes these two again, with the three event triggers.
    for name in ("event_text_immutable", "source_line_ad"):
        conn.execute(f"DROP TRIGGER {name}")
    conn.execute("ALTER TABLE event_row RENAME TO event_row_v3")
    table = TEXT_TABLES_SQL[TEXT_TABLES_SQL.index("CREATE TABLE event_row") :]
    execute_script(conn, table)
    conn.execute(
        f"INSERT INTO event_row(id, {_COLUMNS}, text_id)"
        f" SELECT id, {_COLUMNS}, text_id FROM event_row_v3 ORDER BY id"
    )
    conn.execute("DROP TABLE event_row_v3")
    execute_script(conn, EVENT_SQL)
    _finish(conn)


def migrate(conn: sqlite3.Connection) -> None:
    """Move a known schema-2 store to the current format.

    The caller holds the open write transaction and checks the store with
    ``known_v2`` first. Each change happens in that transaction, so a
    failure leaves the schema-2 store unchanged.

    Args:
        conn: Writer connection inside ``BEGIN IMMEDIATE``.
    """
    execute_script(conn, TEXT_TABLES_SQL)

    def keyed(text: str) -> str:
        return store_text.text_key(text)

    conn.create_function(_KEY_FUNCTION, 1, keyed, deterministic=True)
    try:
        conn.execute(
            "INSERT OR IGNORE INTO event_text(key, text)"
            f" SELECT {_KEY_FUNCTION}(text), text FROM event ORDER BY id"
        )
        conn.execute(
            f"INSERT INTO event_row(id, {_COLUMNS}, text_id)"
            f" SELECT e.id, {_COLUMNS}, (SELECT t.id FROM event_text t"
            f" WHERE t.key = {_KEY_FUNCTION}(e.text)) FROM event e"
        )
    finally:
        conn.create_function(_KEY_FUNCTION, 1, None)
    # The full-text index keeps its rows: ids and texts do not change.
    conn.execute("DROP TABLE event")
    execute_script(conn, EVENT_SQL)
    conn.execute(
        "INSERT INTO raw_backfill(source_id) SELECT id FROM source"
        " WHERE status = 'active' AND root != 'cursor-imports'"
        " AND cursor_line > 0"
    )
    _finish(conn)
