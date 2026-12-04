"""Copy the knowledge of a bundle, with the origin at the end of each id."""

from __future__ import annotations

import sqlite3

__all__ = ["merge_knowledge"]


def _suffixed(column: str) -> str:
    """SQL for ``column`` with ``@ORIGIN`` added unless it ends with one."""
    return (
        f"(CASE WHEN substr({column}, -13, 1) = '@' THEN {column}"
        f" ELSE {column} || '@' || :o END)"
    )


_REQUEST_COLUMNS = (
    "provider, from_line, through_line, boundary_hash, scope_json,"
    ' policy_json, policy_digest, "trigger", origin, created_at'
)
_EVIDENCE_COLUMNS = (
    "provider, line, part, line_sha256, source_version,"
    " projection_version, original_locator_json, selector_json,"
    " selector_digest, evidence_type, authority, scope_json, excerpt, state,"
    " selected_at"
)


def _stubs(conn: sqlite3.Connection, params: dict[str, str]) -> None:
    """Copy the requests and the evidence that imported knowledge cites.

    A copied request is complete, so learning never runs it again.
    """
    conn.execute(
        "INSERT OR IGNORE INTO main.review_request(id, duplicate_key,"
        f" thread_id, session_root, state, {_REQUEST_COLUMNS})"
        f" SELECT {_suffixed('id')}, {_suffixed('duplicate_key')},"
        f" {_suffixed('thread_id')}, {_suffixed('session_root')},"
        f" 'completed', {_REQUEST_COLUMNS} FROM b.review_request"
        " WHERE id IN (SELECT request_id FROM b.knowledge_version"
        " WHERE knowledge_id IN (SELECT bid FROM m_know))",
        params,
    )
    conn.execute(
        "INSERT OR IGNORE INTO main.review_evidence(id, thread_id,"
        f" session_root, {_EVIDENCE_COLUMNS})"
        f" SELECT {_suffixed('id')}, {_suffixed('thread_id')},"
        f" {_suffixed('session_root')}, {_EVIDENCE_COLUMNS}"
        " FROM b.review_evidence WHERE id IN (SELECT evidence_id"
        " FROM b.knowledge_support WHERE knowledge_id IN"
        " (SELECT bid FROM m_know))",
        params,
    )


def _versions(conn: sqlite3.Connection, params: dict[str, str]) -> None:
    """Copy the versions, claims, support links and search text."""
    know = "(SELECT bid FROM m_know)"
    conn.execute(
        "INSERT OR IGNORE INTO main.knowledge_version(knowledge_id, revision,"
        " request_id, form, kind, scope_json, content_json, reason, origin,"
        " expiry_json, created_at, erased_at)"
        " SELECT (SELECT nid FROM m_know WHERE bid = v.knowledge_id),"
        f" v.revision, {_suffixed('v.request_id')}, v.form, v.kind,"
        " v.scope_json, v.content_json, v.reason, v.origin, v.expiry_json,"
        " v.created_at, v.erased_at FROM b.knowledge_version v"
        f" WHERE v.knowledge_id IN {know}",
        params,
    )
    conn.execute(
        "INSERT OR IGNORE INTO main.knowledge_claim(knowledge_id, revision,"
        " claim_key, text, dependency_keys_json, state)"
        " SELECT (SELECT nid FROM m_know WHERE bid = c.knowledge_id),"
        " c.revision, c.claim_key, c.text, c.dependency_keys_json, c.state"
        f" FROM b.knowledge_claim c WHERE c.knowledge_id IN {know}"
    )
    conn.execute(
        "INSERT OR IGNORE INTO main.knowledge_support(knowledge_id,"
        " revision, claim_key, evidence_id)"
        " SELECT (SELECT nid FROM m_know WHERE bid = s.knowledge_id),"
        f" s.revision, s.claim_key, {_suffixed('s.evidence_id')}"
        f" FROM b.knowledge_support s WHERE s.knowledge_id IN {know}",
        params,
    )
    conn.execute(
        "INSERT INTO main.knowledge_fts(knowledge_id, revision, text)"
        " SELECT m.nid, f.revision, f.text FROM b.knowledge_fts f"
        " JOIN m_know m ON m.bid = f.knowledge_id WHERE NOT EXISTS"
        " (SELECT 1 FROM main.knowledge_fts g WHERE g.knowledge_id = m.nid"
        " AND g.revision = f.revision)"
    )


def merge_knowledge(
    conn: sqlite3.Connection, origin: str, own_origin: str
) -> int:
    """Add the knowledge of the bundle that the store does not hold yet.

    Args:
        conn: Writer connection in the merge transaction, with the bundle
            attached as ``b``.
        origin: The origin of the owner of the bundle.
        own_origin: The origin id of this store. Its rows come back as the
            bundle holds them, so the merge skips them.

    Returns:
        The number of new knowledge entries.
    """
    params = {"o": origin, "me": own_origin}
    conn.execute(
        "CREATE TEMP TABLE m_know AS SELECT id AS bid,"
        f" {_suffixed('id')} AS nid FROM b.knowledge"
        " WHERE NOT (substr(id, -13, 1) = '@' AND substr(id, -12) = :me)",
        params,
    )
    before = conn.execute("SELECT count(*) FROM main.knowledge").fetchone()[0]
    _stubs(conn, params)
    conn.execute(
        "INSERT INTO main.knowledge(id, current_revision, state,"
        " retracted_at, retracted_reason)"
        " SELECT m.nid, k.current_revision, k.state, k.retracted_at,"
        " k.retracted_reason FROM b.knowledge k JOIN m_know m ON m.bid = k.id"
        " WHERE true ON CONFLICT(id) DO UPDATE SET"
        " current_revision = excluded.current_revision,"
        " state = excluded.state, retracted_at = excluded.retracted_at,"
        " retracted_reason = excluded.retracted_reason"
    )
    after = conn.execute("SELECT count(*) FROM main.knowledge").fetchone()[0]
    _versions(conn, params)
    return int(after - before)
