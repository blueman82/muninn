"""Admit the owner messages of a part and judge each item of a run."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from muninn.knowledge_models import AddNote, Change, ReviewResult
from muninn.knowledge_scope import scope_applies
from muninn.query.quotes import find_span
from muninn.query.terms import parse_ref
from muninn.review_binding import adjacent_gap
from muninn.review_evidence import initial_evidence
from muninn.review_evidence_models import (
    EvidenceRecord,
    EvidenceWindow,
    SourceRef,
)
from muninn.review_models import RequestView, ReviewPolicy
from muninn.review_progress import check_window, source_row
from muninn.review_prompt import Answer, Item
from muninn.review_read_budget import ReadBudget
from muninn.review_selectors import MAX_SCAN_BYTES

_REASON = "Learned from an owner message."
_NOTHING = "No item passed the checks."


@dataclass(frozen=True)
class OwnerMessage:
    """Hold one owner message of a part and its stored evidence."""

    text: str
    line: int
    records: tuple[EvidenceRecord, ...]


def _store(
    conn: sqlite3.Connection, request_id: str, record: EvidenceRecord
) -> EvidenceRecord:
    """Persist a selection once and link it to the request.

    Args:
        conn: Store connection in the caller's transaction.
        request_id: Request that read the record.
        record: Checked selection.

    Returns:
        The record under its stored identity.
    """
    existing = conn.execute(
        "SELECT id FROM review_evidence WHERE provider=? AND thread_id=? "
        "AND line=? AND part=? AND line_sha256=? AND projection_version=? "
        "AND selector_digest=?",
        (
            record.provider,
            record.thread_id,
            record.line,
            record.part,
            record.line_sha256,
            record.projection_version,
            record.selector_digest,
        ),
    ).fetchone()
    if existing is None:
        data = record.model_dump(mode="json")
        for field in ("scope", "selector", "original_locator"):
            data[f"{field}_json"] = json.dumps(data.pop(field))
        conn.execute(
            f"INSERT INTO review_evidence({','.join(data)}) "
            f"VALUES({','.join('?' for _ in data)})",
            tuple(data.values()),
        )
    else:
        record = record.model_copy(update={"id": existing[0]})
    conn.execute(
        "INSERT OR IGNORE INTO review_input VALUES(?,?)",
        (request_id, record.id),
    )
    return record


def admit_owners(
    conn: sqlite3.Connection, home: Path, view: RequestView
) -> dict[str, OwnerMessage]:
    """Store each direct owner message of a part as request evidence.

    Args:
        conn: Store connection with no open transaction, under the writer
            lock.
        home: Data directory.
        view: The claimed request.

    Returns:
        The owner messages by their REF, in transcript order.

    Raises:
        ValueError: If Muninn cannot read the part, or the part holds
            erased content.
    """
    # The part passed the read limit. This reads the same lines again.
    found = initial_evidence(home, view.window, MAX_SCAN_BYTES).excerpts
    output: dict[str, OwnerMessage] = {}
    conn.execute("BEGIN IMMEDIATE")
    source = source_row(conn, view.window.source)
    for record in found:
        if (
            record.authority != "direct_owner"
            or record.evidence_type != "owner_statement"
        ):
            continue
        event = conn.execute(
            "SELECT text FROM event WHERE source_id=? AND line=? AND part=? "
            "AND line_sha256=? AND role='user' AND kind='prompt' "
            "AND flags & 8 = 0",
            (source["id"], record.line, record.part, record.line_sha256),
        ).fetchone()
        if event is None:
            continue
        ref = (
            f"{record.provider}:{record.thread_id}:"
            f"{record.line}.{record.part}"
        )
        held = output.get(ref)
        output[ref] = OwnerMessage(
            event["text"],
            record.line,
            (*(held.records if held else ()), _store(conn, view.id, record)),
        )
    conn.commit()
    return output


def _reply(
    conn: sqlite3.Connection,
    home: Path,
    view: RequestView,
    owner: OwnerMessage,
    ref: str,
    policy: ReviewPolicy,
) -> EvidenceRecord | None:
    """Admit the assistant reply directly before an owner message.

    Args:
        conn: Store connection in the caller's transaction.
        home: Data directory.
        view: The running request.
        owner: The cited owner message.
        ref: REF of the claimed reply.
        policy: Installed policy.

    Returns:
        The stored reply, or None when it is not directly before or is
        from a different project.
    """
    try:
        provider, thread, line, part = parse_ref(ref)
        if (provider, thread) != (
            view.window.source.provider,
            view.window.source.thread_id,
        ):
            return None
        source = source_row(conn, view.window.source)
        event = conn.execute(
            "SELECT line_sha256 FROM event WHERE source_id=? AND line=? "
            "AND part=? AND kind='reply' AND flags & 8 = 0",
            (source["id"], line, part),
        ).fetchone()
        if event is None:
            return None
        window = EvidenceWindow(
            source=SourceRef(provider=source["provider"], thread_id=thread),
            from_line=line,
            through_line=line,
            boundary_hash=event[0],
        )
        replies = [
            record
            for record in initial_evidence(
                home, window, MAX_SCAN_BYTES
            ).excerpts
            if record.evidence_type == "assistant_report"
            and record.part == part
        ]
        # The commit would refuse the whole answer for such a record.
        if not replies or not scope_applies(replies[-1].scope, view.scope):
            return None
        if not adjacent_gap(
            conn,
            replies[-1],
            owner.records[0],
            ReadBudget(policy.max_input_bytes),
        ):
            return None
    except ValueError:
        return None
    return _store(conn, view.id, replies[-1])


def _change(
    conn: sqlite3.Connection,
    home: Path,
    view: RequestView,
    owners: dict[str, OwnerMessage],
    item: Item,
    policy: ReviewPolicy,
) -> Change | None:
    """Turn one item into a new note, or refuse it."""
    owner = owners.get(item.ref)
    sentence = item.sentence.strip()
    if (
        owner is None
        or find_span(owner.text, item.quote) is None
        or len(sentence.splitlines()) != 1
    ):
        return None
    records = list(owner.records)
    if item.context_ref is not None:
        reply = _reply(conn, home, view, owner, item.context_ref, policy)
        if reply is None:
            return None
        records.insert(0, reply)
    return AddNote(
        action="add",
        form="note",
        kind=item.kind,
        scope=view.scope,
        content=sentence,
        conditions=[],
        evidence_refs=[record.id for record in records],
        reason=_REASON,
    )


def judge(
    conn: sqlite3.Connection,
    home: Path,
    view: RequestView,
    owners: dict[str, OwnerMessage],
    answer: Answer,
    policy: ReviewPolicy,
) -> ReviewResult:
    """Keep the items that provable facts support, each on its own.

    Args:
        conn: Store connection in the caller's transaction.
        home: Data directory.
        view: The running request.
        owners: Owner messages of the part by REF.
        answer: The answer of the run.
        policy: Installed policy.

    Returns:
        The result to commit.

    Raises:
        ValueError: If the part holds an erased or changed line.
    """
    check_window(
        conn,
        view.window,
        view.scope,
        policy,
        budget=ReadBudget(policy.max_input_bytes),
    )
    changes = [
        change
        for item in answer.items
        if (change := _change(conn, home, view, owners, item, policy))
        is not None
    ]
    return ReviewResult(
        schema_version=1,
        changes=changes,
        unresolved=[],
        no_change_reason=None if changes else _NOTHING,
    )
