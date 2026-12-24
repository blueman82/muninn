"""muninn erase: remove sessions, event lines or matching text for good.

``erase`` needs caller-held writer ownership and established producer
pause for real erasure; ``run_erase`` establishes both. Targets are
collected first. One transaction then inserts the tombstones, deletes the
events (their FTS rows go under secure-delete), scrubs revisioned knowledge
and review content, and deletes source rows of erased sessions. Tombstones
and logs hold ids and hashes only; residue needles and rare terms stay in
memory. Provider transcripts are never touched, only listed.
"""

from __future__ import annotations

import os
import shlex
import sqlite3
import time
from collections.abc import Mapping
from contextlib import ExitStack, suppress
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from muninn import ingest, query, store, store_text
from muninn.erase_busy import refuse_if_read, take_back_if_read
from muninn.erase_collect import (
    Target,
    collect_event,
    collect_knowledge,
    collect_match,
    collect_session,
    content_tombstones,
)
from muninn.erase_inplace import apply_changes
from muninn.erase_keep import collect_keep
from muninn.erase_leftover import leftovers, plan_check
from muninn.erase_residue import (
    aside_files,
    erased_texts,
    rare_terms,
    residue_scan,
    vocab_left,
)
from muninn.erase_select import (
    NO_KEEP,
    NO_STORED_SESSION,
    Keep,
    SelectError,
    find_session,
    resolve_keep,
    resolve_origin,
    session_known,
    tail_origin,
)
from muninn.hook_pending import forget
from muninn.knowledge_erase import (
    ErasureSummary,
    erase_attempt_material,
    erase_support_closure,
)
from muninn.origin import LOCAL, join, split
from muninn.store_maint import clear_unused, maintenance_connection
from muninn.tombstone_names import TOMBSTONE_FILE
from muninn.tombstones import append_tombstones, reapply_tombstones

__all__ = [
    "MIN_MATCH",
    "NOT_COVERED",
    "TOMBSTONE_FILE",
    "EraseRequest",
    "erase",
    "reapply_tombstones",
    "residue_scan",
    "run_erase",
    "run_erase_request",
]

MIN_MATCH = 4  # a 1-3 character match would erase nearly everything
NOT_COVERED = (
    "provider transcripts: muninn never deletes them (see provider_files)",
    "Time Machine and other backups",
    "free filesystem blocks (FileVault encrypts them at rest)",
)
# Copies of session content made by other tools; listed, never deleted.
_DERIVED = (
    ".codex/plugins/cache/muninn-local",
    ".codex/memories",
)


@dataclass(frozen=True)
class EraseRequest:
    """Group one selection and its dry-run intent without validating early.

    An unknown full ``session`` id gets note ``no_stored_session``. A 2+ fit
    prefix gets ``ambiguous_session``. With ``origin`` or a bundle, an unknown
    full keep id gets ``keep_session_unknown``. An end unlike ``origin`` gets
    ``origin_mismatch``. A unique 8+ char prefix names its session. Other short
    ids get a refusal as keep ids or with ``strict_ids``, else name themselves.
    """

    session: str | None = None
    event_ref: str | None = None
    match: str | None = None
    dry_run: bool = False
    origin: str | None = None
    keep: Keep = field(default_factory=Keep)
    strict_ids: bool = False


def _pick_mode(
    session: str | None,
    event_ref: str | None,
    match: str | None,
    keep: Keep = NO_KEEP,
) -> str:
    """Return which selector was given, or raise if not exactly one."""
    if keep and not (session or event_ref or match):
        return "keep"
    picked = [
        mode
        for mode, value in (
            ("session", session),
            ("event", event_ref),
            ("match", match),
        )
        if value is not None
    ]
    if len(picked) != 1:
        raise ValueError("give exactly one of session, event_ref, match")
    if match is not None and len(match.strip()) < MIN_MATCH:
        raise ValueError(f"match needs at least {MIN_MATCH} characters")
    return picked[0]


def _provider_files(target: Target, roots: Mapping[str, Path]) -> list[str]:
    """List transcript files the erased content came from (never touched)."""
    return sorted(
        {
            (
                s["path"].rsplit("#", 1)[0]
                if s["root"] == "cursor-imports"
                else str(roots[s["root"]] / s["path"])
            )
            for s in target.touched.values()
            if s["root"] in roots or s["root"] == "cursor-imports"
        }
    )


def _out_of_scope(env: Mapping[str, str]) -> list[str]:
    """List other derived copies that exist, for the owner to deal with."""
    home = Path(env.get("HOME") or Path.home())
    return sorted(str(home / r) for r in _DERIVED if (home / r).exists())


def _aside_remove(aside: list[str]) -> str | None:
    """Return a shell command that removes only the listed literal paths."""
    if not aside:
        return None
    return "rm -- " + " ".join(shlex.quote(path) for path in aside)


def aside_report(home: Path) -> dict[str, object]:
    """Name each set-aside store erase cannot scrub, with the removal."""
    aside = aside_files(home)
    return {"aside_files": aside, "aside_remove": _aside_remove(aside)}


def _apply(conn: sqlite3.Connection, target: Target) -> ErasureSummary:
    """Write the plan; the caller wraps this in one transaction."""
    conn.executemany(
        "INSERT INTO tombstone(created_at, provider, level, session_root,"
        " thread_id, line, line_sha256, origin) VALUES (:created_at,"
        " :provider, :level, :session_root, :thread_id, :line,"
        " :line_sha256, :origin)",
        [{"origin": LOCAL, **row} for row in target.tombstones],
    )
    conn.executemany(  # the event_ad trigger removes the FTS rows
        "DELETE FROM event WHERE id = ?", [(i,) for i in target.events]
    )
    summary = erase_support_closure(conn, target.review, time.time())
    conn.executemany(  # source_issue, usage and archived lines cascade
        "DELETE FROM source WHERE id = ?", [(i,) for i in target.sources]
    )
    store_text.drop_tombstoned_lines(conn)
    apply_changes(conn, target.changes)
    return summary


def _commit(conn: sqlite3.Connection, target: Target) -> ErasureSummary:
    """Apply the plan atomically, or leave the database untouched."""
    try:
        conn.execute("BEGIN IMMEDIATE")
        summary = _apply(conn, target)
        conn.execute("COMMIT")
        return summary
    except BaseException:
        # BaseException: an interrupt mid-transaction must not leave the
        # connection holding the write lock or lose the original failure.
        if conn.in_transaction:
            with suppress(BaseException):
                conn.execute("ROLLBACK")
        raise


def _erase_and_verify(
    conn: sqlite3.Connection,
    home: Path,
    target: Target,
    request: EraseRequest,
) -> dict[str, object]:
    """Commit the plan, then measure what survived."""
    check = plan_check(
        conn,
        erased_texts(conn, target),
        target,
        request.match,
        request.origin,
    )
    # Read before the delete, which removes the vocabulary evidence.
    fts_ids = [
        r[0]
        for ident, revision in target.review.versions
        for r in conn.execute(
            "SELECT rowid FROM knowledge_fts WHERE knowledge_id=? AND "
            "revision=?",
            (ident, revision),
        )
    ]
    rare = rare_terms(conn, target.events, fts_ids)
    # Write-ahead: a crash before the commit cannot lose an erasure.
    target.tombstones += content_tombstones(conn, target)
    with take_back_if_read(home):
        append_tombstones(home, target.tombstones)
        summary = _commit(conn, target)
    forget(home, target.sessions)
    working_files = sum(
        erase_attempt_material(home, row[0])
        for ident in target.review.requests
        for row in conn.execute(
            "SELECT id FROM review_attempt WHERE request_id=?", (ident,)
        )
    )
    summary = replace(
        summary,
        working_files=working_files,
        retained_archives=len(aside_files(home)),
    )
    # A held reader can prevent truncation; the residue scan then reports WAL.
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    vocab = vocab_left(conn, rare)
    needles, left, wanted = leftovers(conn, home, check, residue_scan)
    return {
        "review": asdict(summary),
        "vocab": vocab,
        "needles": needles,
    } | clear_unused(conn, home, left, lambda: residue_scan(home, wanted))


def erase(
    conn: sqlite3.Connection,
    *,
    home: Path,
    session: str | None = None,
    event_ref: str | None = None,
    match: str | None = None,
    dry_run: bool = False,
    env: Mapping[str, str] = os.environ,
) -> dict[str, object]:
    """Erase one session (with its forks), one event line or matching text.

    Exactly one of ``session``, ``event_ref`` and ``match`` is given. The
    caller holds ``store.writer_lock`` and, for real erasure, has established
    the writer lock through ``maintenance_connection``. This low-level
    function never acquires it. A ``ValueError`` propagates when
    not exactly one selector is given, ``match`` is shorter than
    ``MIN_MATCH`` characters or ``event_ref`` is malformed; a
    ``LookupError`` when ``event_ref`` matches no thread, several threads
    or no event. These are raised by callees, so they are described here
    rather than in a Raises section. A ``SelectError`` with the message
    ``ambiguous_session`` propagates for a short ``session`` id of two or
    more sessions.

    Args:
        conn: Read-write connection.
        home: Data directory.
        session: Session root id to erase, or a prefix of 8 or more
            characters that fits one stored session.
        event_ref: ``provider:thread:line.part`` of one event.
        match: Literal text; every text containing it is erased.
        dry_run: Report the counts without changing anything.
        env: Environment, for provider roots and ``HOME``.

    Returns:
        Counts and paths only, and never erased text or the match string. A
        session erase adds ``session`` with the full id, and ``note`` with
        ``no_stored_session`` when no session or tombstone has that id.
    """
    return _erase(
        conn,
        home,
        EraseRequest(session, event_ref, match, dry_run),
        env,
    )


def _resolve(conn: sqlite3.Connection, request: EraseRequest) -> EraseRequest:
    """Replace the origin, the session id and the keep ids with full ids."""
    origin = (
        None
        if request.origin is None
        else resolve_origin(conn, request.origin)
    )
    session = request.session
    if session is not None:
        owner, root = find_session(
            conn, session, origin, strict=request.strict_ids
        )
        session = join(root, owner)
    keep = resolve_keep(conn, request.keep, origin)
    return replace(request, session=session, origin=origin, keep=keep)


def _collect(
    conn: sqlite3.Connection, request: EraseRequest, mode: str
) -> Target:
    """Fill the plan for the selector of the resolved request."""
    target = Target()
    origin = request.origin
    if mode == "keep":
        if origin is None:
            raise SelectError("keep_needs_bundle_or_origin")
        collect_keep(conn, target, request.keep, origin)
    elif request.session is not None:
        collect_session(conn, target, request.session)
    elif request.event_ref is not None:
        base, owner = tail_origin(request.event_ref, origin)
        collect_event(conn, target, join(base, owner))
    elif request.match is not None:
        collect_match(conn, target, request.match, origin)
    return target


def _erase(
    conn: sqlite3.Connection,
    home: Path,
    request: EraseRequest,
    env: Mapping[str, str],
) -> dict[str, object]:
    """Collect and erase once under the caller's established barriers."""
    mode = _pick_mode(
        request.session, request.event_ref, request.match, request.keep
    )
    request = _resolve(conn, request)
    target = _collect(conn, request, mode)
    collect_knowledge(conn, target)
    out: dict[str, object] = {
        "dry_run": request.dry_run,
        "mode": mode,
        "sessions": len(target.sessions),
        "sources": len(target.sources),
        "lines": len(target.lines),
        "scrubbed_lines": len(target.changes),
        "events": len(target.events),
        "evidence": len(target.review.evidence),
        "knowledge": len(target.knowledge),
        "tombstones": len(target.tombstones)
        + len(content_tombstones(conn, target)),
        "provider_files": _provider_files(target, ingest.default_roots(env)),
        "out_of_scope": _out_of_scope(env),
        "not_covered": list(NOT_COVERED),
    } | aside_report(home)
    if request.session is not None:
        out["session"] = request.session
        if not session_known(conn, request.session):
            out["note"] = NO_STORED_SESSION
    if mode == "keep":
        out["keep_sessions"] = list(request.keep.sessions)
    if request.dry_run:
        return out
    return out | _erase_and_verify(conn, home, target, request)


def run_erase(
    home: Path,
    *,
    wait_s: float = 15.0,
    session: str | None = None,
    event_ref: str | None = None,
    match: str | None = None,
    dry_run: bool = False,
    env: Mapping[str, str] = os.environ,
) -> dict[str, object]:
    """Erase through one coordinated root, preserving the selector API."""
    return run_erase_request(
        home,
        EraseRequest(session, event_ref, match, dry_run),
        wait_s=wait_s,
        env=env,
    )


def run_erase_request(
    home: Path,
    request: EraseRequest,
    *,
    wait_s: float = 15.0,
    env: Mapping[str, str] = os.environ,
) -> dict[str, object]:
    """Take the writer lock, then erase.

    Real erasure refuses an absent store; dry runs keep their writer-only
    path and may initialize an empty store. Neither creates containment
    evidence.

    Args:
        home: Data directory.
        request: Selector and dry-run intent.
        wait_s: Coordination-acquisition budget, not a whole-command deadline.
        env: Environment, for provider roots and ``HOME``.

    Returns:
        Counts and paths only; never erased text or the match string.
    """
    _pick_mode(request.session, request.event_ref, request.match, request.keep)
    if request.event_ref is not None:
        query.parse_ref(split(request.event_ref)[0])
    with ExitStack() as resources:
        try:
            if request.dry_run:
                resources.enter_context(store.writer_lock(home, wait_s=wait_s))
                conn = store.connect_rw(store.db_path(home))
                resources.callback(conn.close)
            else:
                opened = maintenance_connection(home, wait_s=wait_s)
                with refuse_if_read():
                    conn = resources.enter_context(opened)
            return _erase(conn, home, request, env)
        except BaseException:
            # Secondary cleanup must not hide the original body failure.
            with suppress(BaseException):
                resources.close()
            raise
