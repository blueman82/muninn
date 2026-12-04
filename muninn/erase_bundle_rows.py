"""Delete the rows of an erase in a bundle: knowledge, learning, events.

Everything runs on the private working copy, in the caller's transaction.
Nothing is scrubbed in place. A row of removed data goes, so the bundle
holds no marker of it (ADR 0034).
"""

from __future__ import annotations

import bisect
import sqlite3
from collections import defaultdict

from muninn import store_text
from muninn.erase_bundle_plan import Plan
from muninn.origin import of_id

__all__ = ["delete_rows", "needle_texts"]

_MATCH_KNOWLEDGE = (
    "SELECT DISTINCT v.knowledge_id FROM knowledge_version v"
    " JOIN knowledge k ON k.id = v.knowledge_id"
    " WHERE EXISTS (SELECT 1 FROM json_tree(v.content_json) j"
    "   WHERE j.type = 'text' AND instr(j.atom, ?1) > 0)"
    " OR instr(v.reason, ?1) > 0 OR instr(k.retracted_reason, ?1) > 0"
    " OR EXISTS (SELECT 1 FROM json_tree(v.expiry_json) j"
    "   WHERE j.type = 'text' AND instr(j.atom, ?1) > 0)"
    " OR EXISTS (SELECT 1 FROM knowledge_claim c"
    "   WHERE c.knowledge_id = v.knowledge_id AND c.revision = v.revision"
    "   AND instr(c.text, ?1) > 0)"
)
_KNOWLEDGE_TABLES = (
    "knowledge_fts",
    "knowledge_support",
    "knowledge_claim",
    "knowledge_version",
)


def _fill(conn: sqlite3.Connection, table: str, ids: set[str]) -> None:
    """Put the ids into a fresh temporary table with one column."""
    conn.execute(f"DROP TABLE IF EXISTS temp.{table}")
    conn.execute(f"CREATE TEMP TABLE {table}(id TEXT PRIMARY KEY)")
    conn.executemany(
        f"INSERT INTO temp.{table} VALUES (?)", [(i,) for i in sorted(ids)]
    )


def _evidence_marks(
    conn: sqlite3.Connection, plan: Plan
) -> tuple[set[str], set[str]]:
    """Sort the evidence rows into removed ones and kept ones."""
    removed: set[str] = set()
    kept: set[str] = set()
    for row in conn.execute(
        "SELECT id, provider, thread_id, line, excerpt FROM review_evidence"
    ):
        source = plan.by_thread.get((row["provider"], row["thread_id"]))
        gone = (
            plan.removed_thread(row["provider"], row["thread_id"])
            or (source, row["line"]) in plan.lines
            or (
                plan.match is not None
                and row["excerpt"] is not None
                and plan.match in row["excerpt"]
            )
        )
        if gone:
            removed.add(row["id"])
        elif plan.kept_thread(row["provider"], row["thread_id"]):
            kept.add(row["id"])
    return removed, kept


def _gone_knowledge(
    conn: sqlite3.Connection,
    plan: Plan,
    removed: set[str],
    kept: set[str],
) -> set[str]:
    """Pick the knowledge entries that go with the removed data."""
    support: dict[str, set[str]] = defaultdict(set)
    for row in conn.execute(
        "SELECT knowledge_id, evidence_id FROM knowledge_support"
    ):
        support[row[0]].add(row[1])
    gone: set[str] = set()
    for (ident,) in conn.execute("SELECT id FROM knowledge").fetchall():
        cited = support[ident]
        has_kept = bool(cited & kept)
        if plan.keeps:
            gone_now = plan.knowledge_origin(ident) and not has_kept
        else:
            gone_now = bool(cited & removed) and not has_kept
        if gone_now or (plan.mode == "origin" and of_id(ident) == plan.origin):
            gone.add(ident)
    if plan.match is not None:
        gone.update(
            row[0] for row in conn.execute(_MATCH_KNOWLEDGE, (plan.match,))
        )
    return gone


def _delete_knowledge(conn: sqlite3.Connection, gone: set[str]) -> None:
    """Delete each row of the knowledge entries that go."""
    _fill(conn, "gone_k", gone)
    for table in _KNOWLEDGE_TABLES:
        conn.execute(
            f"DELETE FROM {table} WHERE knowledge_id IN"
            " (SELECT id FROM temp.gone_k)"
        )
    conn.execute(
        "DELETE FROM knowledge WHERE id IN (SELECT id FROM temp.gone_k)"
    )


def _gone_requests(conn: sqlite3.Connection, plan: Plan) -> set[str]:
    """Pick the review requests of removed threads and removed lines."""
    spans: dict[int, list[int]] = defaultdict(list)
    for source, line in sorted(plan.lines):
        spans[source].append(line)
    cited = {
        row[0]
        for row in conn.execute("SELECT request_id FROM knowledge_version")
    }
    matched: set[str] = (
        set()
        if plan.match is None
        else {
            row[0]
            for row in conn.execute(
                "SELECT request_id FROM review_receipt"
                " WHERE instr(no_change_reason, ?) > 0",
                (plan.match,),
            )
        }
    )
    gone: set[str] = set()
    for row in conn.execute(
        "SELECT id, provider, thread_id, from_line, through_line"
        " FROM review_request"
    ):
        lines = spans.get(
            plan.by_thread.get((row["provider"], row["thread_id"]), -1), []
        )
        at = bisect.bisect_left(lines, row["from_line"])
        covers = at < len(lines) and lines[at] <= row["through_line"]
        if (
            plan.removed_thread(row["provider"], row["thread_id"])
            or covers
            or row["id"] in matched
        ):
            gone.add(row["id"])
    # A request that a kept knowledge entry names must stay.
    return gone - cited


def _delete_decisions(conn: sqlite3.Connection, plan: Plan) -> None:
    """Delete the candidates, decisions and unresolved rows of the requests."""
    match = plan.match
    conn.execute("DROP TABLE IF EXISTS temp.gone_c")
    conn.execute(
        "CREATE TEMP TABLE gone_c AS SELECT id FROM memory_candidate"
        " WHERE request_id IN (SELECT id FROM temp.gone_req)"
        " OR (?1 IS NOT NULL AND instr(payload_json, ?1) > 0)",
        (match,),
    )
    conn.execute(
        "INSERT OR IGNORE INTO temp.gone_c SELECT candidate_id"
        " FROM memory_decision WHERE ?1 IS NOT NULL"
        " AND instr(locator_json, ?1) > 0",
        (match,),
    )
    trigger = conn.execute(
        "SELECT sql FROM sqlite_schema WHERE name = 'memory_decision_history'"
    ).fetchone()
    conn.execute("DROP TRIGGER IF EXISTS memory_decision_history")
    conn.execute(
        "DELETE FROM memory_decision WHERE candidate_id IN"
        " (SELECT id FROM temp.gone_c)"
    )
    if trigger is not None:
        conn.execute(trigger[0])
    conn.execute(
        "DELETE FROM memory_candidate_support WHERE candidate_id IN"
        " (SELECT id FROM temp.gone_c)"
    )
    conn.execute(
        "DELETE FROM memory_candidate WHERE id IN (SELECT id FROM temp.gone_c)"
    )
    conn.execute(
        "DELETE FROM unresolved WHERE request_id IN"
        " (SELECT id FROM temp.gone_req)"
        " OR (?1 IS NOT NULL AND instr(item_json, ?1) > 0)",
        (match,),
    )


def _delete_requests(
    conn: sqlite3.Connection, plan: Plan, gone: set[str]
) -> None:
    """Delete the learning rows of the removed requests and threads."""
    _fill(conn, "gone_req", gone)
    _delete_decisions(conn, plan)
    ids = "(SELECT id FROM temp.gone_req)"
    conn.execute(
        "DELETE FROM review_call WHERE attempt_id IN"
        f" (SELECT id FROM review_attempt WHERE request_id IN {ids})"
    )
    for table in ("review_attempt", "review_receipt", "review_input"):
        conn.execute(f"DELETE FROM {table} WHERE request_id IN {ids}")
    conn.execute(f"DELETE FROM review_request WHERE id IN {ids}")
    if plan.match is not None:
        conn.execute(
            "UPDATE review_receipt SET no_change_reason = NULL"
            " WHERE instr(no_change_reason, ?) > 0",
            (plan.match,),
        )
    for row in conn.execute(
        "SELECT provider, thread_id FROM review_source"
    ).fetchall():
        if plan.removed_thread(row[0], row[1]):
            conn.execute(
                "DELETE FROM review_source"
                " WHERE provider = ? AND thread_id = ?",
                tuple(row),
            )


def _delete_evidence(conn: sqlite3.Connection, removed: set[str]) -> None:
    """Delete removed evidence, or empty it when a kept row still cites it."""
    _fill(conn, "gone_ev", removed)
    cited = (
        "SELECT evidence_id FROM knowledge_support"
        " UNION SELECT evidence_id FROM review_input"
        " UNION SELECT evidence_id FROM memory_candidate_support"
        " UNION SELECT owner_evidence_id FROM memory_decision"
        " WHERE owner_evidence_id IS NOT NULL"
        " UNION SELECT display_evidence_id FROM memory_decision"
        " WHERE display_evidence_id IS NOT NULL"
    )
    conn.execute(
        "DELETE FROM review_evidence WHERE id IN (SELECT id FROM temp.gone_ev)"
        f" AND id NOT IN ({cited})"
    )
    conn.execute(
        "UPDATE review_evidence SET excerpt = NULL, state = 'erased'"
        " WHERE id IN (SELECT id FROM temp.gone_ev)"
    )


def _delete_events(conn: sqlite3.Connection, plan: Plan) -> None:
    """Delete the sources, the lines, the events and the archived lines."""
    for source in sorted(plan.sources):
        store_text.clear_source(conn, source)
        for table in ("source_issue", "usage", "raw_backfill"):
            conn.execute(f"DELETE FROM {table} WHERE source_id = ?", (source,))
        conn.execute("DELETE FROM source WHERE id = ?", (source,))
    conn.executemany(
        "DELETE FROM source_line WHERE source_id = ? AND line = ?",
        sorted(plan.lines),
    )
    conn.executemany(
        "DELETE FROM event_row WHERE id = ?", [(i,) for i in plan.events]
    )


def _delete_tombstones(conn: sqlite3.Connection, plan: Plan) -> None:
    """Delete the tombstone rows of removed data, and write none."""
    gone: list[tuple[int]] = []
    for row in conn.execute(
        "SELECT id, provider, level, session_root, thread_id, origin"
        " FROM tombstone"
    ):
        ident = (
            row["session_root"]
            if row["level"] == "session"
            else row["thread_id"]
        )
        if plan.removed_name(row["origin"], row["provider"], ident):
            gone.append((row["id"],))
    conn.executemany("DELETE FROM tombstone WHERE id = ?", gone)
    if plan.mode == "origin":
        conn.execute(
            "DELETE FROM scrub_record WHERE origin = ?", (plan.origin,)
        )
        conn.execute("DELETE FROM origin WHERE id = ?", (plan.origin,))


def needle_texts(conn: sqlite3.Connection, plan: Plan) -> list[str]:
    """Return texts of the data about to go, to look for them afterwards.

    Args:
        conn: Connection to the working copy, before the deletes.
        plan: The plan.

    Returns:
        Event texts and evidence excerpts of removed data.
    """
    texts = [
        row[0]
        for source in sorted(plan.sources)
        for row in conn.execute(
            "SELECT text FROM event WHERE source_id = ?", (source,)
        )
    ]
    texts += [
        row[0]
        for event in plan.events
        for row in conn.execute(
            "SELECT text FROM event WHERE id = ?", (event,)
        )
    ]
    removed, _ = _evidence_marks(conn, plan)
    texts += [
        row[0]
        for ident in sorted(removed)
        for row in conn.execute(
            "SELECT excerpt FROM review_evidence WHERE id = ?"
            " AND excerpt IS NOT NULL",
            (ident,),
        )
    ]
    return texts


def delete_rows(conn: sqlite3.Connection, plan: Plan) -> None:
    """Delete the rows of the plan inside the open transaction.

    Args:
        conn: Connection to the working copy, with ``sqlite3.Row`` rows.
        plan: The plan.
    """
    removed, kept = _evidence_marks(conn, plan)
    _delete_knowledge(conn, _gone_knowledge(conn, plan, removed, kept))
    _delete_requests(conn, plan, _gone_requests(conn, plan))
    _delete_evidence(conn, removed)
    _delete_events(conn, plan)
    _delete_tombstones(conn, plan)
