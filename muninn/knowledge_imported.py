"""Find the knowledge of other people that matches the current project.

Imported knowledge has an ``@ORIGIN`` end on its id (ADR 0033). Its stored
scope names the project of its owner, so the match goes by the events of
its evidence: the merge gave those events the mapped local scope (ADR 0034).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass

from muninn import origin as oid
from muninn.knowledge_models import (
    GuideBody,
    GuideIndex,
    KnowledgeView,
    NoteBody,
    Scope,
)
from muninn.knowledge_read import eligible_current
from muninn.review_json import canonical_json_value

__all__ = ["Imported", "imported_entries", "imported_lists"]

_ROWS = (
    "SELECT k.*,v.revision,v.form,v.kind,v.scope_json,v.content_json,"
    "v.origin,v.expiry_json,v.created_at,v.erased_at,v.request_id "
    "FROM knowledge k JOIN knowledge_version v ON v.knowledge_id=k.id "
    "AND v.revision=k.current_revision WHERE k.state='active' "
    "AND instr(k.id,'@')>0 ORDER BY v.created_at DESC,k.id DESC"
)


@dataclass(frozen=True)
class Imported:
    """One eligible note or guide of another person.

    Attributes:
        entry: The note view, or the guide index entry.
        origin: The origin id of the person.
        label: The label of that origin.
    """

    entry: KnowledgeView | GuideIndex
    origin: str
    label: str


def _in_project(
    conn: sqlite3.Connection,
    evidence: tuple[str, ...],
    origin: str,
    scope_ids: list[int],
) -> bool:
    """Tell whether an event of the evidence has a scope of the project."""
    marks = ",".join("?" * len(scope_ids))
    for ident in evidence:
        found = conn.execute(
            "SELECT provider, thread_id, line, part FROM review_evidence"
            " WHERE id = ?",
            (ident,),
        ).fetchone()
        thread, owner = oid.split(found["thread_id"])
        if (
            owner == origin
            and conn.execute(
                "SELECT 1 FROM event_row e JOIN source s ON s.id = e.source_id"
                " WHERE s.provider = ? AND s.thread_id = ? AND s.origin = ?"
                " AND e.line = ? AND e.part = ?"
                f" AND e.scope_id IN ({marks}) LIMIT 1",
                (
                    found["provider"],
                    thread,
                    origin,
                    found["line"],
                    found["part"],
                    *scope_ids,
                ),
            ).fetchone()
        ):
            return True
    return False


def _rows(
    conn: sqlite3.Connection, scope_ids: list[int], now: float
) -> Iterator[tuple[KnowledgeView, str]]:
    """Stream the eligible imported entries of the project, newest first."""
    for row in conn.execute(_ROWS).fetchall():
        stored = Scope.model_validate_json(row["scope_json"])
        try:
            view, evidence = eligible_current(conn, row, stored, now)
        except ValueError:
            continue
        owner = oid.of_id(view.id)
        if _in_project(conn, evidence, owner, scope_ids):
            yield view, owner


def imported_entries(
    conn: sqlite3.Connection, scope_ids: list[int], now: float
) -> list[Imported]:
    """Return the imported notes and guides of the current project.

    Args:
        conn: Open store connection, inside the caller's snapshot.
        scope_ids: The scope ids of the directory, which may hold the
            global scope. Only the project scopes count.
        now: The time for the expiry check.

    Returns:
        The eligible entries, newest first. They passed the same checks as
        local knowledge, with the stored scope of each item.
    """
    marks = ",".join("?" * len(scope_ids))
    project = [
        row[0]
        for row in conn.execute(
            f"SELECT id FROM scope WHERE kind != 'global' AND id IN ({marks})",
            scope_ids,
        )
    ]
    if not project:
        return []
    labels = {
        row[0]: row[1] for row in conn.execute("SELECT id, label FROM origin")
    }
    found: list[Imported] = []
    for view, owner in _rows(conn, project, now):
        body = view.body
        label = labels.get(owner, owner)
        if isinstance(body, NoteBody):
            found.append(Imported(view, owner, label))
        elif isinstance(body, GuideBody):
            guide = GuideIndex(
                id=view.id,
                revision=view.revision,
                title=body.title,
                scope=body.scope,
            )
            found.append(Imported(guide, owner, label))
    return found


def imported_lists(
    entries: list[Imported], max_bytes: int
) -> dict[str, object]:
    """Build the imported keys of ``know context`` within a byte cap.

    Args:
        entries: The imported entries.
        max_bytes: The cap for the imported lists, as for the local lists.

    Returns:
        ``imported_notes``, ``imported_guides`` and ``imported_truncated``.
        An entry that does not fit is left out whole.
    """
    notes: list[dict[str, object]] = []
    guides: list[dict[str, object]] = []
    omitted = False
    for item in entries:
        dump: dict[str, object] = {
            **item.entry.model_dump(mode="json"),
            "origin": item.origin,
            "origin_label": item.label,
        }
        target = notes if isinstance(item.entry, KnowledgeView) else guides
        target.append(dump)
        size = len(
            canonical_json_value(
                {"imported_notes": notes, "imported_guides": guides}
            ).encode("utf-8")
        )
        if size > max_bytes:
            target.pop()
            omitted = True
    return {
        "imported_notes": notes,
        "imported_guides": guides,
        "imported_truncated": omitted,
    }
