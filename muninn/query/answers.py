"""Small helpers that shape one answer: error dicts, refs, previews."""

from __future__ import annotations

import sqlite3
from typing import Any

from muninn import origin as oid
from muninn.knowledge_models import GuideBody, KnowledgeView, NoteBody, Scope
from muninn.query.constants import (
    CITABLE_KINDS,
    HELD_BACK_FLAGS,
    NOTICE,
    TOOL_OUTPUT,
)

# Answers are plain JSON-serialisable dicts whose shape varies per query.
type Answer = dict[str, Any]

PREVIEW = 200  # chars of one event preview


class BadArgumentError(Exception):
    """Input the query functions refuse; str() is the error code."""


def error(code: str) -> Answer:
    """Return the standard refusal answer for an error code."""
    return {"error": code, "notice": NOTICE}


def event_ref(row: sqlite3.Row) -> str:
    """Return the REF of an event row, with ``@ORIGIN`` for imported data.

    Args:
        row: A row with provider, thread_id, line, part and (for imported
            data) origin.

    Returns:
        ``provider:thread_id:line.part``, and ``@ORIGIN`` after it when the
        row names an origin other than local.
    """
    base = f"{row['provider']}:{row['thread_id']}:{row['line']}.{row['part']}"
    names = row.keys()
    if "origin" not in names:
        return base
    return oid.join(base, row["origin"])


def answer_citable(row: sqlite3.Row) -> bool:
    """Say whether the event may support an answer (not ledger validity)."""
    return bool(
        row["kind"] in CITABLE_KINDS
        and (
            row["thread_class"] == "primary"
            or (
                row["thread_class"] == "subagent"
                and row["kind"] == TOOL_OUTPUT
            )
        )
        and not row["flags"] & HELD_BACK_FLAGS
    )


def preview(text: str) -> str:
    """Collapse whitespace and cut the text to one preview line."""
    return " ".join(text.split())[:PREVIEW]


def knowledge_scopes(
    conn: sqlite3.Connection,
    ids: list[int],
    everywhere: bool,
    task: str | None = None,
) -> list[Scope]:
    """Resolve mapped scopes for authoritative current knowledge readers."""
    if not everywhere and not ids:
        return []
    predicate = (
        ""
        if everywhere
        else "WHERE kind!='global' AND " f"id IN ({','.join('?' * len(ids))})"
    )
    rows = conn.execute(
        f"SELECT key,kind FROM scope {predicate} ORDER BY id",
        () if everywhere else ids,
    )
    return [
        Scope(
            project_id=None if row["kind"] == "global" else row["key"],
            task=None if row["kind"] == "global" else task,
        )
        for row in rows
    ]


def knowledge_preview(view: KnowledgeView) -> Answer:
    """Render a revision-aware preview with governed support identities.

    Args:
        view: A current view with its stored text.

    Returns:
        The preview answer.

    Raises:
        ValueError: If the view has no current body.
    """
    body = view.body
    if isinstance(body, NoteBody):
        text, refs = body.content, body.evidence_refs
    elif isinstance(body, GuideBody):
        text, refs = body.title, body.summary.evidence_refs
    else:
        raise ValueError("knowledge_ineligible")
    return {
        "id": view.id,
        "revision": view.revision,
        "state": view.state,
        "form": body.form,
        "kind": body.kind,
        "text": text[:300],
        "scope": body.scope.model_dump(mode="json"),
        "evidence_refs": refs,
    }
