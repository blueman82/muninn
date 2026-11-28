"""Validate a candidate batch against its evidence and targets."""

from __future__ import annotations

import sqlite3
from typing import NamedTuple

from muninn.knowledge_models import (
    AffectedRevision,
    Change,
    EvidenceId,
    ReviewResult,
    Scope,
    UnresolvedProposal,
)
from muninn.knowledge_write import body_of, claims, target
from muninn.review_binding import Adjacent, owner_supported
from muninn.review_evidence_models import EvidenceRecord
from muninn.review_read_budget import EvidenceLimitError


class OwnerSupport(NamedTuple):
    """Carry how a claim's owner support is checked."""

    adjacent: Adjacent | None = None
    approved_owner: EvidenceId | None = None


_NO_OWNER = OwnerSupport()


class CommitRejectedError(ValueError):
    """Expose a safe rejection code."""


def _target(
    conn: sqlite3.Connection, ref: AffectedRevision, scope: Scope
) -> sqlite3.Row:
    """Convert expected target refusals without swallowing systemic errors."""
    try:
        return target(conn, ref, scope)
    except ValueError as exc:
        if str(exc) not in {"rejected_revision", "rejected_scope"}:
            raise
        raise CommitRejectedError(str(exc)) from None


def _known(
    refs: list[EvidenceId], records: dict[EvidenceId, EvidenceRecord]
) -> None:
    """Reject references outside the revalidated evidence."""
    if not set(refs) <= records.keys():
        raise CommitRejectedError("rejected_evidence")


def _change(
    conn: sqlite3.Connection,
    change: Change,
    scope: Scope,
    records: dict[EvidenceId, EvidenceRecord],
    replaced: set[str],
    allow_missing_owner: bool,
    checks: OwnerSupport,
) -> None:
    """Refuse a change with a wrong scope, target or owner support."""
    if change.scope != scope:
        raise CommitRejectedError("rejected_scope")
    owner = (
        change.kind in {"preference", "decision"} or scope.project_id is None
    )
    if change.action == "replace":
        if change.knowledge_id in replaced:
            raise CommitRejectedError("rejected_revision")
        replaced.add(change.knowledge_id)
        old = _target(
            conn,
            AffectedRevision(
                knowledge_id=change.knowledge_id,
                revision=change.expected_revision,
            ),
            scope,
        )
        owner = owner or old["kind"] in {"preference", "decision"}
    for _, _, refs, _ in claims(body_of(change)):
        _known(refs, records)
        if not owner or allow_missing_owner or checks.approved_owner in refs:
            continue
        try:
            supported = owner_supported(refs, records, checks.adjacent)
        except EvidenceLimitError as exc:
            # A pair that could not be read is a limit, not a wrong owner.
            raise CommitRejectedError(exc.code) from None
        if not supported:
            raise CommitRejectedError("rejected_authority")


def _unresolved(
    conn: sqlite3.Connection,
    proposal: UnresolvedProposal,
    scope: Scope,
    records: dict[EvidenceId, EvidenceRecord],
    replaced: set[str],
) -> None:
    """Check each affected target of an open question."""
    _known(proposal.evidence_refs, records)
    seen: set[str] = set()
    for affected in proposal.affected:
        if affected.knowledge_id in seen or affected.knowledge_id in replaced:
            raise CommitRejectedError("rejected_revision")
        seen.add(affected.knowledge_id)
        _target(conn, affected, scope)


def validate_batch(
    conn: sqlite3.Connection,
    result: ReviewResult,
    scope: Scope,
    evidence: tuple[EvidenceRecord, ...],
    *,
    allow_missing_owner: bool = False,
    owner: OwnerSupport = _NO_OWNER,
) -> None:
    """Refuse the whole batch at its first unsupported item.

    Args:
        conn: Caller-owned transaction with knowledge and source rows.
        result: Proposed changes and unresolved questions.
        scope: The request scope every change must keep.
        evidence: Revalidated evidence cited by the result.
        allow_missing_owner: Stage a candidate before any owner decision.
        owner: Agreement gap reader. It also holds the owner reply of a
            verified decision that the caller applies now. That reply
            proves the claims it backs.

    Raises:
        CommitRejectedError: If evidence, targets or owner support fail.
    """
    records = {r.id: r for r in evidence}
    replaced: set[str] = set()
    for change in result.changes:
        _change(
            conn,
            change,
            scope,
            records,
            replaced,
            allow_missing_owner,
            owner,
        )
    for proposal in result.unresolved:
        _unresolved(conn, proposal, scope, records, replaced)
