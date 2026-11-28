"""Admit immutable review requests and fence their individual attempts."""

from __future__ import annotations

import hashlib
import sqlite3
from uuid import uuid4

from muninn.knowledge_models import AttemptId, RequestId, Scope
from muninn.review_claims import UNKNOWN_CONFIG as UNKNOWN_CONFIG
from muninn.review_claims import claim as _claim
from muninn.review_claims import claim_or_refuse as _claim_or_refuse
from muninn.review_claims import fence as _fence
from muninn.review_claims import request_policy as _policy
from muninn.review_codes import CODES
from muninn.review_evidence_models import EvidenceWindow
from muninn.review_json import canonical_json
from muninn.review_models import (
    AttemptView,
    RequestView,
    ReviewPolicy,
)
from muninn.review_progress import (
    check_window,
    checked_policy,
    digest,
    mark_eligible,
    require_transaction,
    source_progress,
    source_row,
)
from muninn.review_read_budget import ReadBudget
from muninn.review_request_views import attempt_view, request_row, request_view
from muninn.review_settings import POLICY
from muninn.review_state import selection

_RETRYABLE = frozenset({"deadline", "unavailable", "rejected_revision"})
# The wait after the first temporary failures. Later ones wait this last one.
_HOURLY = 3600.0


def enqueue_review(
    conn: sqlite3.Connection,
    window: EvidenceWindow,
    scope: Scope,
    policy: ReviewPolicy,
    trigger: str,
    now: float,
    *,
    budget: ReadBudget | None = None,
) -> RequestView:
    """Deduplicate immutable windows, scopes and policies atomically."""
    require_transaction(conn, now)
    policy = checked_policy(policy)
    if trigger not in {"explicit", "reconcile", "hook", "ingest", "history"}:
        raise ValueError("invalid_trigger")
    saved = selection(conn)
    if saved is not None and trigger in {"hook", "reconcile", "ingest"}:
        if (
            saved.project_id is not None
            and saved.project_id != scope.project_id
        ):
            raise ValueError("rejected_scope")
        if saved.mode == "now":
            progress = source_progress(
                conn, source_row(conn, window.source), now
            )
            first = max(window.from_line, progress["activation_line"] + 1)
            if first > window.through_line:
                raise ValueError("incomplete_window")
            window = window.model_copy(update={"from_line": first})
    key = hashlib.sha256(
        (
            canonical_json(window)
            + canonical_json(scope)
            + canonical_json(policy)
        ).encode()
    ).hexdigest()
    existing = conn.execute(
        "SELECT * FROM review_request WHERE duplicate_key=? "
        "AND candidate_id IS NULL",
        (key,),
    ).fetchone()
    budget = (
        budget if budget is not None else ReadBudget(policy.max_input_bytes)
    )
    if existing is not None:
        if existing["state"] not in {"cancelled", "completed"}:
            check_window(conn, window, scope, policy, budget=budget)
        return request_view(existing)
    source, _ = check_window(conn, window, scope, policy, budget=budget)
    source_progress(conn, source, now)
    ident = f"R_{uuid4().hex}"
    conn.execute(
        "INSERT INTO review_request(id,duplicate_key,provider,thread_id,"
        "session_root,from_line,through_line,boundary_hash,scope_json,"
        "policy_json,policy_digest,trigger,origin,state,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?, 'review','pending',?)",
        (
            ident,
            key,
            window.source.provider,
            window.source.thread_id,
            source["session_root"],
            window.from_line,
            window.through_line,
            window.boundary_hash,
            canonical_json(scope),
            canonical_json(policy),
            digest(policy),
            trigger,
            now,
        ),
    )
    mark_eligible(conn, window, now)
    return request_view(request_row(conn, ident))


def claim_attempt(
    conn: sqlite3.Connection,
    request_id: RequestId,
    now: float,
) -> AttemptView:
    """Create one current attempt after checking readiness and policy."""
    return _claim(conn, request_id, now, proposal=False)


def claim_or_refuse_attempt(
    conn: sqlite3.Connection,
    request_id: RequestId,
    now: float,
    ready_at: float | None = None,
) -> AttemptView | RequestView:
    """Claim ready work or durably refuse its unavailable source evidence."""
    return _claim_or_refuse(conn, request_id, now, ready_at)


def claim_proposal(
    conn: sqlite3.Connection,
    request_id: RequestId,
    now: float,
) -> AttemptView:
    """Fence prior work and claim a checked local proposal atomically."""
    return _claim(conn, request_id, now, proposal=True)


def cancel_request(
    conn: sqlite3.Connection,
    request_id: RequestId,
    now: float,
) -> RequestView:
    """Cancel a request until explicit retry, preserving its receipt."""
    require_transaction(conn, now)
    row = request_row(conn, request_id)
    if conn.execute(
        "SELECT 1 FROM review_receipt WHERE request_id=?", (request_id,)
    ).fetchone():
        return request_view(row)
    _fence(conn, row, "operator_cancelled", now)
    conn.execute(
        "UPDATE review_request SET state='cancelled',retry_at=NULL,"
        "cancel_code='operator_cancelled',current_attempt_id=NULL WHERE id=?",
        (request_id,),
    )
    return request_view(request_row(conn, request_id))


def retry_request(
    conn: sqlite3.Connection,
    request_id: RequestId,
    now: float,
) -> RequestView:
    """Reopen the same permitted request for a later fresh attempt."""
    require_transaction(conn, now)
    row = request_row(conn, request_id)
    if conn.execute(
        "SELECT 1 FROM review_receipt WHERE request_id=?", (request_id,)
    ).fetchone():
        return request_view(row)
    _policy(conn, row, budget=ReadBudget(POLICY.max_input_bytes))
    if row["state"] not in {"cancelled", "failed", "waiting"}:
        raise ValueError("request_not_retryable")
    _fence(conn, row, "operator_retry", now)
    conn.execute(
        "UPDATE review_request SET state='pending',retry_at=NULL,"
        "cancel_code='operator_retry',current_attempt_id=NULL WHERE id=?",
        (request_id,),
    )
    return request_view(request_row(conn, request_id))


def fail_attempt(
    conn: sqlite3.Connection,
    attempt_id: AttemptId,
    error_code: str,
    now: float,
) -> RequestView:
    """Record finite failure codes and retry the temporary ones."""
    require_transaction(conn, now)
    if error_code not in CODES:
        raise ValueError("invalid_error_code")
    attempt = attempt_view(conn, attempt_id)
    row = request_row(conn, attempt.request_id)
    if row["current_attempt_id"] != attempt_id or row["state"] != "running":
        raise ValueError("rejected_fenced")
    _fence(conn, row, "failed", now)
    conn.execute(
        "UPDATE review_attempt SET error_code=? WHERE id=?",
        (error_code, attempt_id),
    )
    _retry_state(conn, row, error_code, now)
    return request_view(request_row(conn, attempt.request_id))


def _count(conn: sqlite3.Connection, sql: str, *args: object) -> int:
    """Count the attempts that a query selects."""
    return conn.execute(
        "SELECT count(*) FROM review_attempt a WHERE " + sql, args
    ).fetchone()[0]


def _wait(
    conn: sqlite3.Connection, row: sqlite3.Row, code: str
) -> float | None:
    """Give the seconds before the next attempt, or None to fail.

    For a learner request, time-outs fail it only at the last permitted
    one under the current policy. A missing or failed program and a changed
    revision wait with no end, and a stopped run runs again. Each other
    code, such as a bad answer shape, fails it at once. A decision
    application keeps its bounded schedule.

    Args:
        conn: Caller-owned transaction.
        row: The request.
        code: Failure code, or ``abandoned``.

    Returns:
        The wait in seconds, or None.
    """
    backoff = POLICY.retry_backoff_seconds
    if row["candidate_id"] is not None:
        count = _count(conn, "request_id=?", row["id"])
        permitted = code == "abandoned" or code in _RETRYABLE
        return (
            backoff[count - 1]
            if permitted and 0 < count < POLICY.max_attempts
            else None
        )
    if code == "abandoned":
        return backoff[0]
    if code == "deadline":
        count = _count(
            conn,
            "a.request_id=? AND a.error_code='deadline' AND EXISTS("
            "SELECT 1 FROM review_call c WHERE c.attempt_id=a.id "
            "AND c.policy_digest=?)",
            row["id"],
            digest(POLICY),
        )
        if count >= POLICY.max_attempts:
            return None
        return backoff[max(count, 1) - 1]
    if code not in _RETRYABLE:
        return None
    count = _count(conn, "request_id=? AND error_code=?", row["id"], code)
    waits = (*backoff, _HOURLY)
    return waits[min(max(count, 1), len(waits)) - 1]


def _retry_state(
    conn: sqlite3.Connection, row: sqlite3.Row, code: str, now: float
) -> None:
    """Set the request to wait for its next attempt, or to fail."""
    wait = _wait(conn, row, code)
    retry_at = None if wait is None else now + wait
    conn.execute(
        "UPDATE review_request SET "
        "state=?,retry_at=?,current_attempt_id=NULL WHERE id=?",
        ("waiting" if retry_at is not None else "failed", retry_at, row["id"]),
    )


def recover_attempts(
    conn: sqlite3.Connection,
    now: float,
) -> tuple[RequestId, ...]:
    """Fence attempts a stopped process left running, keeping cancellation."""
    require_transaction(conn, now)
    rows = conn.execute(
        "SELECT r.* FROM review_request r JOIN review_attempt a "
        "ON a.id=r.current_attempt_id WHERE a.ended_at IS NULL "
        "AND NOT EXISTS(SELECT 1 FROM review_receipt c WHERE "
        "c.request_id=r.id)"
    ).fetchall()
    recovered: list[RequestId] = []
    for row in rows:
        _fence(conn, row, "abandoned", now)
        if row["state"] != "cancelled":
            _retry_state(conn, row, "abandoned", now)
            recovered.append(row["id"])
    return tuple(recovered)
