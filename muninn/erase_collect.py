"""Plan exact erasure targets through read-only transcript and graph queries.

The caller uses one collected plan for dry-run counts and atomic erasure.
"""

from __future__ import annotations

import json
import sqlite3

from muninn import decision_erase, query, store_text
from muninn.cli_hook_contract import PROVIDERS
from muninn.erase_copies import collect_copies
from muninn.erase_inplace import plan_changes
from muninn.erase_line_selection import (
    add_line as _add_line,
)
from muninn.erase_line_selection import (
    decision_lines as _decision_lines,
)
from muninn.erase_line_selection import (
    evidence_lines as _evidence_lines,
)
from muninn.erase_target import Content, Target
from muninn.event_model import as_record
from muninn.knowledge_erase import support_closure
from muninn.origin import LOCAL, join, of_id, split
from muninn.raw_spans import BARE_TEXT, LAST_PROMPT, prompt_labels
from muninn.tombstone_intent import IntentRow, TombstoneRow, event_tag
from muninn.tombstone_rows import tombstone_row


def _marks(count: int) -> str:
    """SQL placeholders for ``count`` bound values."""
    return ",".join("?" * count)


def _session_providers(
    conn: sqlite3.Connection, session: str, origin: str
) -> list[str]:
    """Providers that hold the session, or all of them if none do."""
    found: list[str] = [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT provider FROM source WHERE session_root = ?"
            " AND origin = ?",
            (session, origin),
        )
    ]
    return found or list(PROVIDERS)


def _next_frontier(
    conn: sqlite3.Connection,
    target: Target,
    frontier: set[tuple[str, str]],
) -> set[tuple[str, str]]:
    """Gather the frontier's sources; return sessions forked from them."""
    found: set[tuple[str, str]] = set()
    for provider, root in frontier:
        rows = conn.execute(
            "SELECT * FROM source WHERE provider = ? AND session_root = ?"
            " AND origin = ?",
            (provider, root, target.origin),
        ).fetchall()
        threads = {root} | {r["thread_id"] for r in rows}
        target.sources.update((r["id"], r) for r in rows)
        forks = conn.execute(
            "SELECT DISTINCT provider, session_root FROM source"
            " WHERE provider = ? AND origin = ? AND forked_from_id IN"
            f" ({_marks(len(threads))})",
            (provider, target.origin, *threads),
        )
        found |= {(f[0], f[1]) for f in forks} - target.sessions
    return found


def collect_session(
    conn: sqlite3.Connection, target: Target, session: str
) -> None:
    """Collect a session and every session forked from it, transitively.

    A fork's copied prefix is the erased session's own content, so leaving
    the fork behind would keep the text.

    Args:
        conn: Read connection.
        target: Plan to fill.
        session: Session root id; an ``@ORIGIN`` end names imported data.
    """
    session, target.origin = split(session)
    frontier = {
        (p, session) for p in _session_providers(conn, session, target.origin)
    }
    while frontier:  # terminates: next_frontier excludes known sessions
        target.sessions |= frontier
        frontier = _next_frontier(conn, target, frontier)
    target.touched.update(target.sources)
    target.tombstones = [
        tombstone_row(
            provider, "session", session_root=root, origin=target.origin
        )
        for provider, root in sorted(target.sessions)
    ]
    for source_id in target.sources:
        target.events += [
            r[0]
            for r in conn.execute(
                "SELECT id FROM event WHERE source_id = ?", (source_id,)
            )
        ]


def collect_event(conn: sqlite3.Connection, target: Target, ref: str) -> None:
    """Collect the one event line a REF names.

    A malformed ``ref`` makes ``query.parse_ref`` raise ``ValueError``.

    Args:
        conn: Read connection.
        target: Plan to fill.
        ref: ``provider:thread:line.part``; the thread may be a prefix.
            An ``@ORIGIN`` end names imported data, no end names local data.

    Raises:
        LookupError: If the ref matches no thread, several threads, or no
            event.
    """
    base, target.origin = split(ref)
    provider, thread, line, part = query.parse_ref(base)
    sources = conn.execute(
        "SELECT * FROM source WHERE provider = ? AND substr(thread_id, 1, ?)"
        " = ? AND origin = ?",
        (provider, len(thread), thread, target.origin),
    ).fetchall()
    if len(sources) != 1:
        raise LookupError(f"{len(sources)} threads match the ref")
    parts = {
        r[0]
        for r in conn.execute(
            "SELECT part FROM event WHERE source_id = ? AND line = ?",
            (sources[0]["id"], line),
        )
    }
    if part not in parts:
        raise LookupError("no such event")
    _add_line(conn, target, sources[0], line)


def _archive_hits(
    conn: sqlite3.Connection, match: str
) -> list[tuple[int, int]]:
    """Return the source lines whose archived raw line holds the text.

    The raw line is JSON, so the text can also be there in escaped form.
    """
    needles = {
        text.encode("utf-8", "surrogatepass")
        for text in (
            match,
            json.dumps(match)[1:-1],
            json.dumps(match, ensure_ascii=False)[1:-1],
        )
    }
    return [
        (row[0], row[1])
        for ident, body in store_text.raw_lines(conn)
        if any(needle in body for needle in needles)
        for row in conn.execute(
            "SELECT source_id, line FROM source_line WHERE raw_id = ?",
            (ident,),
        )
    ]


def collect_match(
    conn: sqlite3.Connection,
    target: Target,
    match: str,
    origin: str | None = None,
) -> None:
    """Collect literal matches across transcript and governed review content.

    Args:
        conn: Read connection.
        target: Plan to fill.
        match: Literal text to find (no wildcards: ``instr`` is exact).
            The search also covers the archived raw lines.
        origin: Limit the match to the data of this origin, or None for all.
    """
    hits = conn.execute(
        "SELECT DISTINCT source_id, line FROM event WHERE instr(text, ?) > 0",
        (match,),
    ).fetchall()
    for source_id, line in [*hits, *_archive_hits(conn, match)]:
        source = conn.execute(
            "SELECT * FROM source WHERE id = ?", (source_id,)
        ).fetchone()
        if origin is None or source["origin"] == origin:
            _add_line(conn, target, source, line)
    plan = target.review
    # Review rows of an imported origin are stubs with the origin in their
    # ids. The decision rows are local only.
    if origin in (None, LOCAL):
        decision_erase.collect_match(conn, plan, match)

    def mine(ident: str) -> bool:
        return origin is None or of_id(ident) == origin

    plan.evidence.update(
        r[0]
        for r in conn.execute(
            "SELECT id FROM review_evidence WHERE instr(excerpt,?)>0", (match,)
        )
        if mine(r[0])
    )
    plan.versions.update(
        (r[0], r[1])
        for r in conn.execute(
            "SELECT v.knowledge_id,v.revision FROM knowledge_version v "
            "JOIN knowledge k "
            "ON k.id=v.knowledge_id WHERE EXISTS(SELECT 1 FROM "
            "json_tree(v.content_json) j WHERE j.type='text' "
            "AND instr(j.atom,?)>0) OR "
            "instr(v.reason,?)>0 "
            "OR instr(k.retracted_reason,?)>0 OR EXISTS(SELECT 1 FROM "
            "json_tree(v.expiry_json) j WHERE j.type='text' "
            "AND instr(j.atom,?)>0) "
            "OR EXISTS (SELECT 1 FROM knowledge_claim c WHERE "
            "c.knowledge_id=v.knowledge_id AND c.revision=v.revision "
            "AND instr(c.text,?)>0)",
            (match, match, match, match, match),
        )
        if mine(r[0])
    )
    plan.requests.update(
        r[0]
        for r in conn.execute(
            "SELECT request_id FROM review_receipt WHERE "
            "instr(no_change_reason,?)>0",
            (match,),
        )
        if mine(r[0])
    )
    if origin in (None, LOCAL):
        plan.unresolved.update(
            r[0]
            for r in conn.execute(
                "SELECT id FROM unresolved u WHERE EXISTS(SELECT 1 FROM "
                "json_tree(u.item_json) j WHERE j.type='text' "
                "AND instr(j.atom,?)>0)",
                (match,),
            )
        )
    plan = support_closure(
        conn,
        tuple(plan.evidence),
        request_ids=tuple(plan.requests),
        versions=tuple(plan.versions),
        unresolved_ids=tuple(plan.unresolved),
        candidate_ids=tuple(plan.candidates),
        decision_ids=tuple(plan.decisions),
    )
    # Re-admitting the producing inputs must not regenerate matched output.
    for ident in plan.requests:
        plan.evidence.update(
            r[0]
            for r in conn.execute(
                "SELECT evidence_id FROM review_input WHERE request_id=?",
                (ident,),
            )
        )
    target.review = plan


def _repeats(conn: sqlite3.Connection, target: Target) -> list[Content]:
    """Return each different form in which a provider can repeat a message.

    Returns:
        The labels that the erase changes, and the label of each erased
        prompt, because Claude Code can write its first label later. Also
        each erased text without its outer space.
    """
    found = [
        (provider, thread, LAST_PROMPT, label, origin)
        for provider, thread, role, text, origin in target.content
        if provider == "claude" and role == "user" and text.strip()
        for label in sorted(prompt_labels(text))
    ]
    found += [
        (provider, thread, BARE_TEXT, text.strip(), origin)
        for provider, thread, _, text, origin in target.content
        if text.strip() not in ("", text)
    ]
    for source, line, _ in target.changes:
        body = store_text.archived(conn, source, line) or b"{}"
        record = as_record(json.loads(body)) or {}
        if isinstance(record.get(LAST_PROMPT), str):
            provider, thread, origin = conn.execute(
                "SELECT provider, thread_id, origin FROM source WHERE id = ?",
                (source,),
            ).fetchone()
            label = record[LAST_PROMPT]
            found.append((provider, thread, LAST_PROMPT, label, origin))
    return list(dict.fromkeys(found))


def content_tombstones(
    conn: sqlite3.Connection, target: Target
) -> list[TombstoneRow]:
    """Make the content tombstones of a plan.

    Args:
        conn: Connection to the store.
        target: The plan.

    Returns:
        One content tombstone for each planned role and text, and one for
        each different form in which the provider can repeat the text.
    """
    texts = target.content + _repeats(conn, target)
    return [
        tombstone_row(
            provider,
            "line",
            thread_id=thread,
            line=0,
            line_sha256=event_tag(role, text),
            origin=origin,
        )
        for provider, thread, role, text, origin in texts
    ]


def collect_knowledge(conn: sqlite3.Connection, target: Target) -> None:
    """Extend transcript selection to every governed support association."""
    plan = target.review
    # Stub review rows of an imported origin carry the origin in their ids.
    for provider, root in target.sessions:
        root = join(root, target.origin)
        plan.evidence.update(
            r[0]
            for r in conn.execute(
                "SELECT id FROM review_evidence WHERE provider=? AND "
                "session_root=?",
                (provider, root),
            )
        )
        plan.requests.update(
            r[0]
            for r in conn.execute(
                "SELECT id FROM review_request WHERE provider=? AND "
                "session_root=?",
                (provider, root),
            )
        )
    seen: set[str] = set()
    copied: dict[int, set[str]] = {}
    while True:
        before = (len(target.lines), *plan.sizes())
        decision_erase.collect_intents(
            conn,
            plan,
            tuple(IntentRow(**row) for row in target.tombstones),
        )
        plan = support_closure(
            conn,
            tuple(plan.evidence),
            request_ids=tuple(plan.requests),
            versions=tuple(plan.versions),
            unresolved_ids=tuple(plan.unresolved),
            candidate_ids=tuple(plan.candidates),
            decision_ids=tuple(plan.decisions),
        )
        _decision_lines(conn, target, plan)
        collect_copies(conn, target, copied)
        for source_id, line in tuple(target.lines):
            source = target.touched[source_id]
            thread = join(source["thread_id"], source["origin"])
            plan.evidence.update(
                r[0]
                for r in conn.execute(
                    "SELECT id FROM review_evidence WHERE provider=? AND "
                    "thread_id=? "
                    "AND (line=? OR line_sha256 IN (SELECT line_sha256 FROM "
                    "event WHERE source_id=? AND line=?))",
                    (
                        source["provider"],
                        thread,
                        line,
                        source_id,
                        line,
                    ),
                )
            )
            plan.requests.update(
                r[0]
                for r in conn.execute(
                    "SELECT id FROM review_request WHERE provider=? AND "
                    "thread_id=? "
                    "AND from_line<=? AND through_line>=?",
                    (source["provider"], thread, line, line),
                )
            )
        _evidence_lines(conn, target, plan.evidence - seen)
        seen.update(plan.evidence)
        if before == (len(target.lines), *plan.sizes()):
            break
    target.review = plan
    target.knowledge = {ident for ident, _ in target.review.versions}
    target.changes = plan_changes(
        conn,
        target.content,
        events=target.events,
        lines=target.lines,
        sources=target.sources,
    )
