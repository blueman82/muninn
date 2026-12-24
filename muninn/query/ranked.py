"""Ranked search over events and knowledge."""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Mapping
from typing import Any, NamedTuple, Required, TypedDict, Unpack

from muninn.query.answers import Answer, BadArgumentError, error
from muninn.query.constants import (
    ALL_KINDS,
    NOTICE,
    PREVIEW_NOTICE,
    TOOL_OUTPUT,
)
from muninn.query.filters import (
    Where,
    caller_root,
    eligible,
    resolve_session,
    root_of,
    scope_clause,
    scope_label,
    times,
)
from muninn.query.guard import guarded
from muninn.query.hits import (
    CANDIDATES,
    CANDIDATES_SQL,
    PER_SESSION,
    compose,
    expired_omitted,
    knowledge,
    render,
    tally,
)
from muninn.query.index_age import freshness
from muninn.query.paging import paginate
from muninn.query.terms import fts_terms
from muninn.scope import scope_ids_for_read

PAGE_MAX = 30
RECENT_POOL = 50  # entries re-sorted by time when recent=True
OTHER_SCOPES = 5  # labels listed in other_scopes
TOOL_OUTPUT_HITS = 5  # hits in tool_output_hits
TOOL_OUTPUT_CANDIDATES = 40
# Drops the matches of other sessions before their rows are read. The unary
# plus is necessary: without it SQLite runs the MATCH once for each event of
# the session, which took 43 s for the largest one.
_IN_SESSION = (
    "+event_fts.rowid IN (SELECT i.id FROM source o JOIN event_row i"
    " ON i.source_id = o.id WHERE o.session_root = ? AND o.origin = ?)"
)


class SearchArgs(TypedDict, total=False):
    """Keyword arguments of ``search`` after the connection and the query."""

    cwd: Required[str]
    env: Required[Mapping[str, str]]
    all_projects: bool
    kinds: set[str] | None
    provider: str | None
    since: str | None
    until: str | None
    session: str | None
    recent: bool
    limit: int
    page: int
    include_current: bool
    scope: str | None
    include_subagents: bool
    current_session: str | None
    status: Mapping[str, Any] | None
    # Keep only the data of this origin id (``local`` or an origin).
    origin: str | None
    # Hits one session may keep in the whole composed list. Default
    # PER_SESSION; set by the replay benchmark, ignored when ``session`` is
    # given, and callers pass >= 1 (anything lower is an error answer).
    per_session_cap: int
    # Query-term rule: "list" (default), "none" or "df:R"; set by the replay
    # benchmark, see ``fts_terms``. An invalid rule is an error answer.
    terms: str


def _eligibility(
    conn: sqlite3.Connection, args: SearchArgs
) -> tuple[tuple[str, str] | None, Where]:
    """Resolve the session filter and build the eligibility clauses.

    Args:
        conn: Read-only store connection.
        args: The keyword arguments of ``search``.

    Returns:
        The resolved session root and origin (or None) and the eligibility
        clauses.

    Raises:
        BadArgumentError: If the session, a kind, the provider or a date is
            invalid; ``search`` turns it into an error answer.
    """
    session = args.get("session")
    root = resolve_session(conn, session) if session else None
    me = None
    if not args.get("include_current", False):
        current = args.get("current_session")
        me = current and root_of(conn, current)
        me = me or caller_root(conn, args["env"])
    clauses, params = eligible(
        set(args.get("kinds") or ()),
        args.get("provider"),
        times(args.get("since"), args.get("until")),
        args.get("include_subagents", False),
        root,
        me,
        args.get("origin"),
    )
    if root:
        clauses.append(_IN_SESSION)
        params += root
    return root, (clauses, params)


class Candidates(NamedTuple):
    """The bm25 candidate rows of one search and the filters behind them."""

    root: tuple[str, str] | None
    rows: list[sqlite3.Row]
    ids: list[int]
    where: str
    params: list[Any]
    inside: tuple[str, list[Any]]


def candidate_rows(
    conn: sqlite3.Connection,
    fts: str,
    args: SearchArgs,
    limit: int = CANDIDATES,
) -> Candidates:
    """Return the bm25 candidates ``search`` ranks, best first.

    Applies the eligibility, scope and current-session rules of ``search``.

    Args:
        conn: Read-only store connection.
        fts: The FTS5 MATCH string.
        args: The keyword arguments of ``search``.
        limit: How many candidate rows to fetch.

    Returns:
        The session root, the rows and the filters that produced them.

    Raises:
        BadArgumentError: If the session, a kind, the provider or a date is
            invalid.
    """
    root, (clauses, params) = _eligibility(conn, args)
    scope, everywhere = args.get("scope"), args.get("all_projects", False)
    ids = scope_ids_for_read(conn, scope or args["cwd"])
    inside = scope_clause(ids, scope, everywhere)
    where = " AND ".join(clauses)
    rows = conn.execute(
        CANDIDATES_SQL.format(where=f"{where} AND {inside[0]}", limit=limit),
        [fts, *params, *inside[1]],
    ).fetchall()
    return Candidates(root, rows, ids, where, params, inside)


def _tool_output_hits(
    conn: sqlite3.Connection, fts: str, args: SearchArgs
) -> list[Answer]:
    """Return the best tool output hits, apart from the prompt and reply hits.

    They use the filters of the search, with no per-session cap, so they
    never push prompts and replies down. A search with ``kinds`` has none.
    """
    if args.get("kinds"):
        return []
    asked: SearchArgs = {**args, "kinds": {TOOL_OUTPUT}}
    found = candidate_rows(conn, fts, asked, TOOL_OUTPUT_CANDIDATES)
    entries, _, _ = compose(
        found.rows,
        TOOL_OUTPUT_HITS,
        per_session=False,
        tools=False,
        per_session_cap=PER_SESSION,
    )
    shown = entries[:TOOL_OUTPUT_HITS]
    return render(conn, fts, shown, entries, Counter(), 1 << 30)


def _other_scopes(other: Counter[str]) -> dict[str, int]:
    """Return the biggest outside scopes, ties broken by label."""
    ranked = sorted(other.items(), key=lambda kv: (-kv[1], kv[0]))
    return dict(ranked[:OTHER_SCOPES])


def _knowledge_part(
    conn: sqlite3.Connection, fts: str, ids: list[int], args: SearchArgs
) -> Answer:
    """Return current previews and supported expired omission counts."""
    everywhere, origin = args.get("all_projects", False), args.get("origin")
    part: Answer = {"knowledge": knowledge(conn, fts, ids, everywhere, origin)}
    omitted = expired_omitted(conn, fts, ids, everywhere, origin)
    if omitted:
        part["knowledge_expired_omitted"] = omitted
    return part


def _outside_note(outside: int) -> str:
    """Say that every match lies outside the searched scope."""
    return (
        f"0 matches in this scope; {outside} matches outside"
        " this scope; use --all-projects"
    )


def _check_keywords(args: Mapping[str, object]) -> None:
    """Reject unknown or missing keywords, much like a signature would.

    Unlike a real signature it reports only the first missing keyword.

    ``search`` takes ``**args`` only because a signature with this many
    parameters trips the argument-count limit; the type checker sees the
    keywords through ``SearchArgs``, so the runtime check lives here.

    Args:
        args: The keyword arguments passed to ``search``.

    Raises:
        TypeError: A keyword is unknown, or ``cwd``/``env`` is missing.
    """
    for name in args:
        if name not in SearchArgs.__annotations__:
            raise TypeError(
                f"search() got an unexpected keyword argument {name!r}"
            )
    # Spelled out: with postponed annotations TypedDict cannot see Required.
    for name in ("cwd", "env"):
        if name in args:
            continue
        raise TypeError(
            f"search() missing required keyword-only argument: {name!r}"
        )


def _stages(
    total: Counter[str],
    other: Counter[str],
    candidates: int,
    capped: tuple[int, int],
    hits: list[dict[str, Any]],
) -> dict[str, int]:
    """Count one search's matches, candidates, capped and returned hits."""
    return {
        "matches": sum(total.values()) + sum(other.values()),
        "in_scope": sum(total.values()),
        "candidates": candidates,
        "session_capped": capped[0],
        "tool_capped": capped[1],
        "returned": len(hits),
    }


def _refusal(bad: BadArgumentError) -> Answer:
    """Return the error answer of a bad argument. ``bad_kind`` lists kinds."""
    refusal = error(str(bad))
    if refusal["error"] == "bad_kind":
        refusal["valid_kinds"] = list(ALL_KINDS)
    return refusal


def _pool(entries: list[Answer], recent: bool) -> list[Answer]:
    """Return the entries to show, newest first when ``recent`` is set."""
    if not recent:
        return entries
    return sorted(
        entries[:RECENT_POOL], key=lambda e: e["row"]["ts"] or "", reverse=True
    )


@guarded
def search(
    conn: sqlite3.Connection, query: str, **args: Unpack[SearchArgs]
) -> Answer:
    """Return ranked events and knowledge: OR of terms, bm25.

    Tool output hits come in their own list, ``tool_output_hits``, with at
    most 5 hits. ``kinds`` asks for exact kinds and leaves that list empty.
    While event hits remain, a page keeps that list within 1,100 bytes. The
    cut hits come on the next page, and ``tool_output_has_more`` says so.

    Default scope is the repo of cwd (worktrees and subdirs fold in) plus
    global transcript scope; knowledge stays in its mapped project.
    ``scope`` narrows to events whose cwd equals it
    exactly, ``all_projects`` drops the filter. The caller's own session
    (env, or ``current_session``) is left out unless ``include_current``.
    ``session`` lists matches in one session (a root or unambiguous
    prefix) with no per-session cap; candidates are still limited to
    CANDIDATES and paged. Knowledge (page 1, not in a session listing) ignores
    kinds, provider and times. ``include_subagents`` adds subagent threads
    and the reports a parent thread stores as harness/agent_message.

    Args:
        conn: Read-only store connection.
        query: Free search text.
        **args: ``cwd`` and ``env`` are required. Optional: ``all_projects``,
            ``kinds``, ``provider``, ``since``, ``until``, ``session``,
            ``recent``, ``limit`` (default 10), ``page`` (default 1),
            ``include_current``, ``scope``, ``include_subagents``,
            ``current_session``, ``per_session_cap``, ``terms`` and ``status``.
            ``per_session_cap`` has the default PER_SESSION. ``terms`` is the
            query-term rule, with the default ``list``. Both are tuning knobs
            and not CLI flags. ``status`` is a parsed status.json.

    Returns:
        The answer, or ``{"error": code}`` for bad input.

    Raises:
        TypeError: If a keyword is unknown or ``cwd`` or ``env`` is missing.
        StoreUnavailableError: If the store cannot be read (through
            ``guarded``).
        HotJournalError: If a crashed writer left a journal (through
            ``guarded``).
    """
    _check_keywords(args)
    limit = min(max(args.get("limit", 10), 1), PAGE_MAX)
    page = max(args.get("page", 1), 1)
    cap = args.get("per_session_cap")
    cap = PER_SESSION if cap is None else cap
    if cap < 1:
        return error("per_session_cap must be >= 1")
    status = args.get("status")
    try:
        fts, _ = fts_terms(conn, query, args.get("terms", "list"))
    except ValueError as bad:
        return error(str(bad))
    out: Answer = {
        "notice": NOTICE,
        "preview_notice": PREVIEW_NOTICE,
        "knowledge": [],
        "hits": [],
        "tool_output_hits": [],
        "tool_output_has_more": False,
    }
    if fts is None:
        return out | {"note": "no searchable terms", **freshness(status)}
    try:
        found = candidate_rows(conn, fts, args)
    except BadArgumentError as bad:
        return _refusal(bad)
    scope, everywhere = args.get("scope"), args.get("all_projects", False)
    total, other = tally(conn, fts, found.where, found.params, found.inside)
    entries, session_capped, tool_capped = compose(
        found.rows,
        limit,
        per_session=found.root is None,
        tools=not args.get("kinds") and found.root is None,
        per_session_cap=cap,
    )
    pool = _pool(entries, args.get("recent", False))
    # A session listing is not capped, so it must not annotate from a cap.
    hits = render(
        conn, fts, pool, entries, total, cap if found.root is None else 1 << 30
    )
    out |= {
        "scope": scope_label(conn, found.ids, scope, everywhere),
        "hits": hits,
        "page": page,
        "limit": limit,
        "other_scopes": _other_scopes(other),
        "stages": _stages(
            total, other, len(found.rows), (session_capped, tool_capped), hits
        ),
    }
    out["tool_output_hits"] = _tool_output_hits(conn, fts, args)
    if found.root is None:
        out |= _knowledge_part(conn, fts, found.ids, args)
    if not total and other:
        out["note"] = _outside_note(sum(other.values()))
    return paginate(hits, out | freshness(status), limit, page)
