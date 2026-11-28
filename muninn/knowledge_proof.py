"""Give the owner's own words that prove stored knowledge, on request."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable

from muninn.knowledge_models import (
    EvidenceId,
    GuideBody,
    KnowledgeView,
    NoteBody,
    ReviewResult,
)
from muninn.knowledge_write import body_of, claims

_SPEAKER = {"owner_statement": "owner", "assistant_report": "assistant"}


def proof_text(conn: sqlite3.Connection, refs: list[EvidenceId]) -> str | None:
    """Return the cited full owner and paired reply text.

    Args:
        conn: Readable store connection.
        refs: Evidence references of one claim.

    Returns:
        The full redacted messages in transcript order, each marked with its
        speaker, or None when no full owner message is cited.
    """
    marks = ",".join("?" for _ in refs)
    rows = conn.execute(
        "SELECT evidence_type,authority,selector_json,excerpt FROM "
        f"review_evidence WHERE id IN ({marks}) AND state='live' "
        "AND excerpt IS NOT NULL ORDER BY provider,thread_id,line,part",
        refs,
    ).fetchall()
    whole = [
        row
        for row in rows
        if (selector := json.loads(row["selector_json"])).get("start") is None
        and selector.get("end") is None
    ]
    if not any(
        row["evidence_type"] == "owner_statement"
        and row["authority"] == "direct_owner"
        for row in whole
    ):
        return None
    return "\n\n".join(
        f"[{_SPEAKER[row['evidence_type']]}] {row['excerpt']}"
        for row in whole
        if row["evidence_type"] == "assistant_report"
        or (
            row["evidence_type"] == "owner_statement"
            and row["authority"] == "direct_owner"
        )
    )


def _distinct_proofs(
    conn: sqlite3.Connection, bodies: Iterable[NoteBody | GuideBody]
) -> list[str]:
    """Return each distinct full proof that the claims of the bodies cite."""
    found = (
        proof_text(conn, refs)
        for body in bodies
        for _, _, refs, _ in claims(body)
    )
    return list(dict.fromkeys(text for text in found if text is not None))


def owner_proofs(conn: sqlite3.Connection, view: KnowledgeView) -> list[str]:
    """Return the full proofs to print beside the stored text.

    Args:
        conn: Readable store connection.
        view: A knowledge view with its stored text.

    Returns:
        One full proof for each distinct cited owner message and reply.
    """
    return [] if view.body is None else _distinct_proofs(conn, [view.body])


def candidate_proofs(
    conn: sqlite3.Connection, result: ReviewResult
) -> list[str]:
    """Return the full proofs cited by a staged candidate, for the owner.

    Args:
        conn: Readable store connection.
        result: The candidate's frozen changes.

    Returns:
        One full proof for each distinct cited owner message and reply.
    """
    return _distinct_proofs(conn, (body_of(c) for c in result.changes))
