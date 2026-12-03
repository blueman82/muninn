"""Migrate a known schema-2 store to the current format in place.

The migration reads no transcript. It keeps each event id, source, scope,
tombstone and knowledge row, and stores each distinct text one time. The
first ingest pass after it archives the old lines of each active source.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3

from muninn import store_text, tombstone_key
from muninn.store_knowledge_schema import STORE_META_SQL
from muninn.store_schema import (
    EVENT_SQL,
    SCHEMA_VERSION,
    TEXT_TABLES_SQL,
    execute_script,
)

FROM_VERSION = 2
# The layout fingerprints of the schema-2 stores that the runtime made.
V2_SHAPES = frozenset(
    {
        "ec7fd6d4a91b3ac65fe10b54ecdd36372213a0427cb6cab0d4e2400f613be1e9",
        "37baee7221debd915fe5ba1ee2ba88ff3dea7f3f3a8bf6c219f5b7d6df01f06f",
        "6f6dc97dce9dd9ce09ef4429b10f7d70245826b2d4b132c28e4676e21bdf91c8",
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


def known_v2(conn: sqlite3.Connection) -> bool:
    """Tell whether a store has a known schema-2 layout and marker.

    Args:
        conn: Any connection to the store.

    Returns:
        True when the migration accepts the store.
    """
    if conn.execute("PRAGMA user_version").fetchone()[0] != FROM_VERSION:
        return False
    if fingerprint(conn) not in V2_SHAPES:
        return False
    marker = conn.execute(
        "SELECT singleton, format, version FROM store_meta"
    ).fetchall()
    return [tuple(row) for row in marker] == [
        (1, "muninn-knowledge", FROM_VERSION)
    ]


def migrate(conn: sqlite3.Connection) -> None:
    """Move a known schema-2 store to the current format.

    The caller holds the open write transaction and checks the store with
    ``known_v2`` first. Each change happens in that transaction, so a
    failure leaves the schema-2 store unchanged.

    Args:
        conn: Writer connection inside ``BEGIN IMMEDIATE``.

    Raises:
        tombstone_key.TombstoneKeyError: If the key is damaged, or is
            missing while keyed tombstones exist.
    """
    key = tombstone_key.key_for(conn)
    execute_script(conn, TEXT_TABLES_SQL)

    def keyed(text: str) -> str:
        return store_text.text_key(key, text)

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
    # The marker CHECK names the version, so the table is made again.
    conn.execute("DROP TABLE store_meta")
    execute_script(conn, STORE_META_SQL)
    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
