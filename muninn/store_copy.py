"""Copy inventoried durable rows into an unpublished marked store."""

from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
import time
from collections.abc import Sequence

from muninn import (
    knowledge_read,
    review_state,
    store,
    store_text,
)
from muninn.knowledge_models import Scope
from muninn.knowledge_write import claims

BASE_TABLES = (
    "scope",
    "scope_path",
    "source",
    "event_text",
    "event_row",
    "raw_line",
    "source_line",
    "raw_backfill",
    "usage",
    "source_issue",
    "tombstone",
    "scrub_record",
    "origin",
)
# The new store starts with its own row for the local origin; the copy
# replaces it with the rows of the old store, which keeps its store id.
_BOOTSTRAPPED = ("store_meta", "review_control", "origin")
# Stores before schema 3 keep each event with its own text.
_OLD_BASE_TABLES = (
    "scope",
    "scope_path",
    "source",
    "event",
    "usage",
    "source_issue",
    "tombstone",
)
GOVERNED_TABLES = (
    "store_meta",
    "review_control",
    "review_source",
    "review_request",
    "review_attempt",
    "review_call",
    "review_evidence",
    "review_input",
    "knowledge",
    "knowledge_version",
    "knowledge_claim",
    "knowledge_support",
    "unresolved",
    "review_receipt",
    "memory_candidate",
    "memory_decision",
    "memory_candidate_support",
)
# The marked current format keeps an exact DDL identity.
_SHAPES = {
    # A fresh store, and stores that an earlier release moved to schema 4.
    4: frozenset(
        {"d61cabea7dbfe5561140b0bf7d37a897ec79ea6f2cc94b0dba17996e7e5b5a07"}
    ),
    5: frozenset(
        {"ff073c6748bd90ee39c708fe445b003c0d958d68bec621e1727d474a280e7bcb"}
    ),
    1: frozenset(
        {
            "535cd228a984e4d5cd6f98787a33c657359bf780753c73ec33885a2ed62ddc3c",
            "9ebab010e421fd9d431a439dc6aa25be7b47eaeada00c160ae05d63a35b6592f",
        }
    ),
}
_LEGACY_TABLES = {
    "citation",
    "event",
    "knowledge",
    "knowledge_log",
    "scope",
    "scope_path",
    "source",
    "source_issue",
    "tombstone",
    "usage",
}
_LEGACY_VIRTUAL = {"event_fts", "knowledge_fts"}
# The unmarked legacy store also has user_version 3, but no marker.
_LEGACY_VERSION = 3
# The copy plan names a legacy source with this number.
_LEGACY = 0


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


def _legacy(conn: sqlite3.Connection) -> bool:
    """Tell an unmarked legacy store from the marked current format."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    return version == _LEGACY_VERSION and not review_state.available(
        conn, "store_meta"
    )


def _shape(conn: sqlite3.Connection) -> int:
    """Require a supported legacy table set or marked current schema."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if _legacy(conn):
        tables = {
            row[1]: row[2]
            for row in conn.execute("PRAGMA main.table_list")
            if row[0] == "main" and not row[1].startswith("sqlite_")
        }
        ordinary = {name for name, kind in tables.items() if kind == "table"}
        virtual = {name for name, kind in tables.items() if kind == "virtual"}
        shadows = {name for name, kind in tables.items() if kind == "shadow"}
        if (
            ordinary != _LEGACY_TABLES
            or virtual != _LEGACY_VIRTUAL
            or any(
                kind not in {"table", "virtual", "shadow"}
                for kind in tables.values()
            )
            or any(
                not name.startswith(("event_fts_", "knowledge_fts_"))
                for name in shadows
            )
        ):
            raise ValueError("cutover_source_mismatch")
        return version
    if fingerprint(conn) not in _SHAPES.get(version, frozenset()):
        raise ValueError("cutover_source_mismatch")
    if version == 1:
        marker = conn.execute("SELECT * FROM store_meta").fetchall()
        if [tuple(row) for row in marker] != [(1, "muninn-knowledge", 1)]:
            raise store.StoreUnavailableError("cutover_required")
    elif version == store.SCHEMA_VERSION:
        store.assert_store_format(conn)
    return version


def _columns(conn: sqlite3.Connection, table: str) -> str:
    """Quote the columns of an already inventoried program-selected table."""
    return ",".join(
        f'"{row[1]}"' for row in conn.execute(f'PRAGMA table_info("{table}")')
    )


def _digest(
    conn: sqlite3.Connection, table: str, columns: str | None = None
) -> tuple[int, str]:
    """Hash framed scalar types and values in stable column order."""
    columns = columns or _columns(conn, table)
    digest = hashlib.sha256()
    count = 0
    for row in conn.execute(
        f'SELECT {columns} FROM "{table}" ORDER BY {columns}'
    ):
        values = [
            (
                type(value).__name__,
                value.hex() if isinstance(value, bytes) else value,
            )
            for value in row
        ]
        encoded = json.dumps(
            values, separators=(",", ":"), ensure_ascii=True
        ).encode()
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
        count += 1
    return count, digest.hexdigest()


def _empty(conn: sqlite3.Connection) -> None:
    """Accept only untouched current bootstrap rows and no governed content."""
    if _shape(conn) != store.SCHEMA_VERSION:
        raise ValueError("cutover_target_mismatch")
    optional = (
        ("learning_setup",)
        if review_state.available(conn, "learning_setup")
        else ()
    )
    for table in BASE_TABLES + GOVERNED_TABLES + optional:
        if table in _BOOTSTRAPPED:
            continue
        if conn.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone():
            raise ValueError("cutover_target_not_empty")
    control = conn.execute("SELECT * FROM review_control").fetchall()
    if [tuple(row) for row in control] != [(1, 0, 0, None, None, None)]:
        raise ValueError("cutover_target_not_empty")
    if conn.execute("SELECT 1 FROM knowledge_fts LIMIT 1").fetchone():
        raise ValueError("cutover_target_not_empty")


def _copy(
    source: sqlite3.Connection,
    target: sqlite3.Connection,
    tables: Sequence[str],
    source_version: int,
) -> dict[str, int]:
    """Copy each complete row and check independently read target checksums."""
    result: dict[str, int] = {}
    for table in tables:
        if table == "event":
            result[table] = _copy_events(source, target)
            continue
        columns = _columns(source, table)
        projected = source_version == 1 and table == "review_request"
        wanted = _columns(target, table)
        # An older store has no origin column; its rows get the default.
        if wanted != columns and wanted not in (
            columns + ',"origin"',
            columns + ',"candidate_id","decision_revision"' * projected,
        ):
            raise ValueError("cutover_source_mismatch")
        if source_version != store.SCHEMA_VERSION and table == "store_meta":
            # An older marker names its own version. The target keeps its own.
            if [
                tuple(row)
                for row in target.execute("SELECT * FROM store_meta")
            ] != [(1, "muninn-knowledge", store.SCHEMA_VERSION)]:
                raise ValueError("cutover_checksum_mismatch")
            result[table] = 1
            continue
        if table in _BOOTSTRAPPED:
            target.execute(f'DELETE FROM "{table}"')
        marks = ",".join("?" for _ in columns.split(","))
        waiting = source_version >= 2 and table == "review_request"
        where = " WHERE candidate_id IS NULL" if waiting else ""
        target.executemany(
            f'INSERT INTO "{table}" ({columns}) VALUES({marks})',
            source.execute(f'SELECT * FROM "{table}"{where}'),
        )
        if waiting:
            continue
        before = _digest(source, table)
        if before != _digest(target, table, columns):
            raise ValueError("cutover_checksum_mismatch")
        result[table] = before[0]
    return result


def _tables(source: sqlite3.Connection, version: int) -> tuple[str, ...]:
    """Return the tables to copy from a source of one format."""
    base = BASE_TABLES if version == store.SCHEMA_VERSION else _OLD_BASE_TABLES
    if version == _LEGACY:
        return base
    governed = tuple(
        table
        for table in GOVERNED_TABLES
        if version >= 2 or not table.startswith("memory_")
    )
    optional = (
        ("learning_setup",)
        if review_state.available(source, "learning_setup")
        else ()
    )
    return base + governed + optional


def _copy_events(
    source: sqlite3.Connection, target: sqlite3.Connection
) -> int:
    """Copy older events, each with its own text, into shared texts."""
    columns = _columns(source, "event")
    if columns + ',"text_id"' != _columns(target, "event"):
        raise ValueError("cutover_source_mismatch")
    names: tuple[str, ...] = ("id", "text", *store_text.EVENT_COLUMNS)
    for row in source.execute(f"SELECT {', '.join(names)} FROM event"):
        event: dict[str, object] = dict(zip(names, row, strict=True))
        store_text.add_event(target, event, row[1], row[0])
    before = _digest(source, "event")
    if before != _digest(target, "event", columns):
        raise ValueError("cutover_checksum_mismatch")
    return before[0]


def _application_requests(
    source: sqlite3.Connection, target: sqlite3.Connection
) -> int:
    """Copy bound requests after their accepted decisions satisfy triggers."""
    columns = _columns(source, "review_request")
    marks = ",".join("?" for _ in columns.split(","))
    target.executemany(
        f"INSERT INTO review_request ({columns}) VALUES({marks})",
        source.execute(
            "SELECT * FROM review_request WHERE candidate_id IS NOT NULL"
        ),
    )
    before = _digest(source, "review_request")
    if before != _digest(target, "review_request"):
        raise ValueError("cutover_checksum_mismatch")
    return before[0]


def rebuild_indexes(conn: sqlite3.Connection) -> None:
    """Derive FTS only from current eligible normalized content.

    Args:
        conn: Caller-owned marked connection inside the copy transaction.
    """
    conn.execute("INSERT INTO event_fts(event_fts) VALUES('rebuild')")
    conn.execute("DELETE FROM knowledge_fts")
    factory = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        scopes = conn.execute(
            "SELECT DISTINCT v.scope_json FROM knowledge k "
            "JOIN knowledge_version v ON v.knowledge_id=k.id "
            "AND v.revision=k.current_revision WHERE k.state='active'"
        )
        now = time.time()
        indexed: set[str] = set()
        for row in scopes:
            scope = Scope.model_validate_json(row[0])
            for view in knowledge_read.current_knowledge(conn, scope, now):
                if view.body is not None and view.id not in indexed:
                    indexed.add(view.id)
                    text = "\n".join(claim[1] for claim in claims(view.body))
                    conn.execute(
                        "INSERT INTO knowledge_fts VALUES(?,?,?)",
                        (view.id, view.revision, text),
                    )
    finally:
        conn.row_factory = factory


def _validate(conn: sqlite3.Connection) -> None:
    """Require actual FK and physical integrity checks on the copied store."""
    if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("cutover_foreign_keys")
    if [tuple(row) for row in conn.execute("PRAGMA quick_check")] != [("ok",)]:
        raise ValueError("cutover_integrity")


def validate_source(conn: sqlite3.Connection) -> int:
    """Read-check supported legacy or marked sources without acquiring state.

    The caller owns the connection, snapshot and maintenance barriers. This
    operation opens, initializes, writes and commits nothing. Validation
    applies only to the caller's current snapshot; copying validates again.

    Args:
        conn: Caller-owned readable connection to a supported source.

    Returns:
        One for a marked schema 1 source, three for an unmarked legacy
        source, or four for the current format.

    Raises:
        ValueError: If source shape, foreign keys or integrity are invalid.
        store.StoreUnavailableError: If the current format marker is absent.
        sqlite3.Error: If SQLite cannot inspect the source.
    """
    version = _shape(conn)
    _validate(conn)
    return version


def copy_governed_state(
    source: sqlite3.Connection,
    target: sqlite3.Connection,
) -> dict[str, int]:
    """Copy supported durable state atomically without acquiring resources.

    The caller owns both connections and maintenance barriers. The target
    must be an unpublished, newly initialized marked store. Source and
    target must have no active transaction. The copy owns only its read
    snapshot and target transaction, never their connections or pathnames.
    Replay current erasure intent in autocommit after this call, then
    validate and synchronize before publication. Legacy knowledge is kept
    solely in the caller's retained source archive.

    Args:
        source: Connection to the exact legacy or marked current source.
        target: Empty marked-schema connection, never an exposed store.

    Returns:
        Verified row counts for every copied durable table.

    Raises:
        ValueError: If transaction, format, emptiness or validation fails.
        sqlite3.Error: If SQLite cannot copy or commit the complete state.
    """
    if source is target or source.in_transaction or target.in_transaction:
        raise ValueError("cutover_transaction")
    source.execute("BEGIN")
    try:
        version = validate_source(source)
        if _legacy(source):
            version = _LEGACY
        _empty(target)
        target.execute("BEGIN IMMEDIATE")
        try:
            target.execute("PRAGMA defer_foreign_keys=ON")
            result = _copy(source, target, _tables(source, version), version)
            if version >= 2:
                result["review_request"] = _application_requests(
                    source, target
                )
            rebuild_indexes(target)
            _validate(target)
            target.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                target.execute("ROLLBACK")
            raise
    except BaseException:
        with contextlib.suppress(BaseException):
            source.execute("ROLLBACK")
        raise
    else:
        source.execute("ROLLBACK")
        return result
