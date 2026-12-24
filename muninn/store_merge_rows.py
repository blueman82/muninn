"""Copy the sources, events, raw lines, tombstones and scrub records."""

from __future__ import annotations

import sqlite3
from typing import Any

from muninn import classify, scrub_spans, scrub_store, store_text
from muninn.origin import LOCAL
from muninn.tombstone_intent import KEY_FIELDS
from muninn.tombstones import event_tag

__all__ = [
    "add_events",
    "add_raw_lines",
    "add_scrub_records",
    "add_sources",
    "add_tombstones",
    "base_ids",
    "mapped",
    "remove_erased",
    "scrub_held_lines",
]

_SOURCE_COLUMNS = (
    "provider, thread_id, session_root, parent_thread_id, forked_from_id,"
    " thread_class, class_reason, replay_mode, replay_before, root, path,"
    " first_line_sha256, ino, size, mtime_ns, cursor_bytes, cursor_line,"
    " anchor_offset, anchor_sha256, skipped_lines, classifier_version,"
    " first_seen, last_seen"
)
_EVENT_COLUMNS = (
    "line, part, byte_offset, line_sha256, seq, ts, role, kind, tag, cwd,"
    " flags"
)


def mapped(column: str) -> str:
    """SQL for an origin of the bundle: its ``local`` data gets ``:o``."""
    return f"(CASE {column} WHEN '{LOCAL}' THEN :o ELSE {column} END)"


def base_ids(conn: sqlite3.Connection) -> dict[str, int]:
    """Return the largest row id of each table that the merge extends."""
    return {
        name: conn.execute(
            f"SELECT coalesce(max(id), 0) FROM main.{name}"
        ).fetchone()[0]
        for name in (
            "source",
            "event_row",
            "raw_line",
            "tombstone",
            "scrub_record",
        )
    }


def add_sources(conn: sqlite3.Connection, params: dict[str, str]) -> None:
    """Copy the sources as ``missing`` and fill ``m_src`` (bundle to local).

    Args:
        conn: Writer connection in the merge transaction.
        params: The origin ``o`` and the own origin ``me``.
    """
    conn.execute(
        "CREATE TEMP TABLE m_source AS SELECT id AS bid,"
        f" {mapped('origin')} AS org FROM b.source"
        f" WHERE {mapped('origin')} != :me",
        params,
    )
    conn.execute(
        f"INSERT OR IGNORE INTO main.source({_SOURCE_COLUMNS}, status,"
        " parse_state, origin) SELECT "
        + ", ".join(f"s.{c.strip()}" for c in _SOURCE_COLUMNS.split(","))
        + ", 'missing', NULL, m.org FROM b.source s"
        " JOIN m_source m ON m.bid = s.id"
    )
    conn.execute(
        "CREATE TEMP TABLE m_src AS SELECT s.id AS bid, n.id AS lid"
        " FROM b.source s JOIN m_source m ON m.bid = s.id"
        " JOIN main.source n ON n.origin = m.org AND n.provider = s.provider"
        " AND n.thread_id = s.thread_id"
    )


def add_tombstones(
    conn: sqlite3.Connection, params: dict[str, str], base: int
) -> list[dict[str, Any]]:
    """Copy the tombstones that the store does not hold yet.

    Args:
        conn: Writer connection in the merge transaction.
        params: The origin ``o`` and the own origin ``me``.
        base: The largest tombstone id before the merge.

    Returns:
        The new tombstones as journal rows.
    """
    org = mapped("t.origin")
    same = " AND ".join(f"n.{c} IS t.{c}" for c in KEY_FIELDS if c != "origin")
    conn.execute(
        "INSERT INTO main.tombstone(created_at, provider, level,"
        " session_root, thread_id, line, line_sha256, origin)"
        " SELECT t.created_at, t.provider, t.level, t.session_root,"
        f" t.thread_id, t.line, t.line_sha256, {org} FROM b.tombstone t"
        f" WHERE {org} != :me AND NOT EXISTS (SELECT 1 FROM main.tombstone n"
        f" WHERE n.origin = {org} AND {same})",
        params,
    )
    fields = [*KEY_FIELDS, "created_at"]
    rows = conn.execute(
        f"SELECT {', '.join(fields)} FROM main.tombstone WHERE id > ?"
        " ORDER BY id",
        (base,),
    ).fetchall()
    return [dict(zip(fields, row, strict=True)) for row in rows]


def _tagged_events(conn: sqlite3.Connection) -> set[int]:
    """Return the events whose content tag an imported tombstone names."""
    wanted: dict[tuple[str, str, str], set[str]] = {}
    for org, provider, thread, tag in conn.execute(
        "SELECT t.origin, t.provider, t.thread_id, t.line_sha256"
        " FROM main.tombstone t WHERE t.level = 'line' AND t.line = 0"
        " AND t.origin != 'local'"
    ):
        wanted.setdefault((org, provider, thread), set()).add(tag)
    dead: set[int] = set()
    for (org, provider, thread), tags in wanted.items():
        rows = conn.execute(
            "SELECT e.id, e.role, t.text FROM main.event_row e"
            " JOIN main.source s ON s.id = e.source_id"
            " JOIN main.event_text t ON t.id = e.text_id"
            " WHERE s.origin = ? AND s.provider = ? AND s.thread_id = ?",
            (org, provider, thread),
        )
        dead.update(
            i for i, role, text in rows if event_tag(role, text) in tags
        )
    return dead


def remove_erased(conn: sqlite3.Connection, base_event: int) -> int:
    """Remove the events and sources that a tombstone of the same origin names.

    Args:
        conn: Writer connection in the merge transaction.
        base_event: The largest event id before the merge.

    Returns:
        The number of events that the store held before the merge and that
        the tombstones removed.
    """
    conn.execute(
        "CREATE TEMP TABLE m_gone AS SELECT DISTINCT s.id AS id"
        " FROM main.source s JOIN main.tombstone t ON t.origin = s.origin"
        " AND t.provider = s.provider AND ((t.level = 'session'"
        " AND t.session_root = s.session_root) OR (t.level = 'thread'"
        " AND t.thread_id = s.thread_id)) WHERE s.origin != 'local'"
    )
    conn.execute(
        "CREATE TEMP TABLE m_dead AS SELECT id FROM main.event_row"
        " WHERE source_id IN (SELECT id FROM m_gone)"
    )
    conn.execute(
        "INSERT INTO m_dead SELECT e.id FROM main.event_row e"
        " JOIN main.source s ON s.id = e.source_id"
        " JOIN main.tombstone t ON t.origin = s.origin"
        " AND t.provider = s.provider AND t.thread_id = s.thread_id"
        " AND t.level = 'line' AND t.line > 0 AND t.line = e.line"
        " AND t.line_sha256 = e.line_sha256"
        " WHERE s.origin != 'local' AND e.id NOT IN (SELECT id FROM m_dead)"
    )
    conn.executemany(
        "INSERT OR IGNORE INTO m_dead VALUES (?)",
        [(i,) for i in _tagged_events(conn)],
    )
    removed = conn.execute(
        "SELECT count(*) FROM m_dead WHERE id <= ?", (base_event,)
    ).fetchone()[0]
    conn.execute(
        "DELETE FROM main.event_row WHERE id IN (SELECT id FROM m_dead)"
    )
    conn.execute(
        "DELETE FROM main.source_line WHERE EXISTS (SELECT 1 FROM"
        " main.tombstone t JOIN main.source s ON s.origin = t.origin"
        " AND s.provider = t.provider AND s.thread_id = t.thread_id"
        " WHERE t.level = 'line' AND s.origin != 'local'"
        " AND s.id = source_line.source_id AND t.line = source_line.line)"
    )
    conn.execute("DELETE FROM main.source WHERE id IN (SELECT id FROM m_gone)")
    return int(removed)


def add_events(conn: sqlite3.Connection, base_event: int) -> None:
    """Copy the events and the texts that the store does not hold yet.

    Args:
        conn: Writer connection in the merge transaction.
        base_event: The largest event id before the merge.
    """
    conn.execute(
        "CREATE TEMP TABLE m_ev(bid INTEGER PRIMARY KEY, lid INTEGER,"
        " fresh INTEGER NOT NULL)"
    )
    conn.execute(
        "INSERT INTO m_ev SELECT e.id, n.id, 0 FROM b.event_row e"
        " JOIN m_src s ON s.bid = e.source_id JOIN main.event_row n"
        " ON n.source_id = s.lid AND n.line = e.line AND n.part = e.part"
    )
    conn.execute(
        "INSERT INTO m_ev SELECT e.id, ? + row_number() OVER (ORDER BY e.id),"
        " 1 FROM b.event_row e JOIN m_src s ON s.bid = e.source_id"
        " WHERE e.id NOT IN (SELECT bid FROM m_ev)",
        (base_event,),
    )
    conn.execute(
        "INSERT OR IGNORE INTO main.event_text(key, text)"
        " SELECT t.key, t.text FROM b.event_text t WHERE t.id IN"
        " (SELECT e.text_id FROM b.event_row e JOIN m_ev m ON m.bid = e.id"
        " WHERE m.fresh = 1)"
    )
    columns = ", ".join(f"e.{c.strip()}" for c in _EVENT_COLUMNS.split(","))
    conn.execute(
        "INSERT INTO main.event_row(id, source_id, scope_id, parent_event_id,"
        f" text_id, {_EVENT_COLUMNS}) SELECT m.lid, s.lid, sc.lid,"
        " (SELECT p.lid FROM m_ev p WHERE p.bid = e.parent_event_id),"
        f" (SELECT n.id FROM main.event_text n JOIN b.event_text t"
        f" ON t.key = n.key WHERE t.id = e.text_id), {columns}"
        " FROM b.event_row e JOIN m_ev m ON m.bid = e.id AND m.fresh = 1"
        " JOIN m_src s ON s.bid = e.source_id"
        " JOIN m_scope sc ON sc.bid = e.scope_id ORDER BY m.lid"
    )


def add_raw_lines(conn: sqlite3.Connection) -> None:
    """Copy the archived raw lines that the store does not hold yet."""
    todo = (
        "FROM b.source_line l JOIN m_src s ON s.bid = l.source_id"
        " WHERE NOT EXISTS (SELECT 1 FROM main.source_line n"
        " WHERE n.source_id = s.lid AND n.line = l.line)"
    )
    conn.execute(
        "INSERT OR IGNORE INTO main.raw_line(key, body) SELECT r.key, r.body"
        f" FROM b.raw_line r WHERE r.id IN (SELECT l.raw_id {todo})"
    )
    conn.execute(
        "INSERT INTO main.source_line(source_id, line, raw_id)"
        " SELECT s.lid, l.line, (SELECT n.id FROM main.raw_line n"
        " JOIN b.raw_line r ON r.key = n.key WHERE r.id = l.raw_id)"
        f" {todo}"
    )


def add_scrub_records(
    conn: sqlite3.Connection, params: dict[str, str]
) -> None:
    """Copy the scrub records that the store does not hold yet."""
    org = mapped("r.origin")
    conn.execute(
        "INSERT INTO main.scrub_record(kind, subject, span_start, span_end,"
        " digest, text_sha256, created_at, origin)"
        " SELECT r.kind, r.subject, r.span_start, r.span_end, r.digest,"
        f" r.text_sha256, r.created_at, {org} FROM b.scrub_record r"
        f" WHERE {org} != :me AND NOT EXISTS (SELECT 1 FROM"
        f" main.scrub_record n WHERE n.origin = {org} AND n.kind = r.kind"
        " AND n.subject = r.subject AND n.span_start IS r.span_start"
        " AND n.span_end IS r.span_end AND n.digest IS r.digest"
        " AND n.text_sha256 = r.text_sha256)",
        params,
    )


def scrub_held_lines(conn: sqlite3.Connection) -> None:
    """Apply the copied scrub records to lines from an earlier merge.

    The owner of the bundle changed these lines after that merge.

    Args:
        conn: Writer connection in the merge transaction.
    """
    held = conn.execute(
        "SELECT s.lid, l.line FROM b.source_line l"
        " JOIN m_src s ON s.bid = l.source_id"
        " JOIN b.raw_line r ON r.id = l.raw_id JOIN main.source_line n"
        " ON n.source_id = s.lid AND n.line = l.line"
        " JOIN main.raw_line m ON m.id = n.raw_id WHERE m.key != r.key"
    ).fetchall()
    scrubs = scrub_spans.load(conn) if held else {}
    for source, line in held:
        body = store_text.archived(conn, source, line) or b""
        spans = scrubs.get((scrub_spans.LINE, classify.record_hash(body)))
        if spans:
            scrub_store.scrub_line(conn, source, line, spans, record=False)
