"""Recall sections of the relevance measure: earlier prompts and replies."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from muninn.obs_sessions import indexed_sessions
from tools import relevance_metrics as m
from tools.relevance_context import (
    HITS,
    Context,
    Session,
    commands,
    labelled_first,
    same_line,
    sample,
)

CUTOFFS = (1, 3, 10)
# The options of ``muninn search`` that a replay keeps, and if each one
# takes a value.
_KEPT = {
    "--all-projects": False,
    "--include-subagents": False,
    "--kind": True,
    "--provider": True,
    "--scope": True,
}
_VALUED = {
    "--since",
    "--until",
    "--session",
    "--origin",
    "--limit",
    "--page",
    "--current-session",
}


@dataclass(frozen=True)
class Pair:
    """A ``muninn search`` call and a ``muninn open REF`` call after it."""

    root: str
    ref: str
    cwd: str
    ts: str
    words: str
    flags: tuple[str, ...]
    opened: str


def sizes(picked: Sequence[object], items: Sequence[object]) -> dict[str, int]:
    """Give the size of a sample and of the items that it came from.

    Args:
        picked: The sample.
        items: Each item that the section can use.

    Returns:
        ``sample`` and ``population``.
    """
    return {"sample": len(picked), "population": len(items)}


def search_args(args: Sequence[str]) -> tuple[str, tuple[str, ...]]:
    """Split the arguments of a ``search`` call into words and options.

    Args:
        args: The arguments after ``search``.

    Returns:
        The query and the options that a replay keeps.
    """
    words = ""
    flags: list[str] = []
    rest = list(args)
    while rest:
        arg = rest.pop(0)
        if arg in _KEPT:
            flags.append(arg)
            if _KEPT[arg] and rest:
                flags.append(rest.pop(0))
        elif arg in _VALUED:
            rest = rest[1:]
        elif not arg.startswith("-") and not words:
            words = arg
    return words, tuple(flags)


def pairs(ctx: Context, provider: str) -> list[Pair]:
    """Find the search and open pairs of the AI threads of a provider.

    Args:
        ctx: The measure context.
        provider: The provider name.

    Returns:
        Each pair of a thread in the split. No other search comes between
        the two calls of a pair.
    """
    found: list[Pair] = []
    last: dict[int, tuple[str, tuple[str, ...], str]] = {}
    for row in ctx.conn.execute(
        "SELECT s.id, s.session_root, s.thread_id, e.line, e.part, e.ts,"
        " e.cwd, e.text FROM event e JOIN source s ON s.id=e.source_id"
        " WHERE s.provider=? AND s.origin='local' AND e.kind='tool_call'"
        " AND e.text LIKE '%muninn%' ORDER BY s.id, e.line, e.part",
        (provider,),
    ):
        source, root = int(row[0]), str(row[1])
        if not ctx.keeps(provider, root):
            continue
        for command in commands(str(row[7])):
            if command[:1] == ["search"] and row[5] is not None:
                words, flags = search_args(command[1:])
                last[source] = (words, flags, str(row[5]))
            elif command[:1] == ["open"] and len(command) > 1:
                if source not in last or not last[source][0]:
                    continue
                words, flags, ts = last[source]
                found.append(
                    Pair(
                        root=root,
                        ref=f"{provider}:{row[2]}:{row[3]}.{row[4]}",
                        cwd=str(row[6] or "/"),
                        ts=ts,
                        words=words,
                        flags=flags,
                        opened=command[1],
                    )
                )
    return found


def labels(ctx: Context, found: Sequence[Pair]) -> dict[str, set[str]]:
    """Map each labelled session to the sessions that it opened.

    Args:
        ctx: The measure context.
        found: The pairs of a provider.

    Returns:
        The opened session roots of each session with a pair.
    """
    out: dict[str, set[str]] = {}
    for pair in found:
        opened = ctx.session_of(pair.opened)
        if opened is not None:
            out.setdefault(pair.root, set()).add(opened)
    return out


def opened_refs(found: Sequence[Pair]) -> dict[str, set[str]]:
    """Map each labelled session to the refs that it opened.

    Args:
        found: The pairs of a provider.

    Returns:
        The opened refs of each session with a pair.
    """
    out: dict[str, set[str]] = {}
    for pair in found:
        out.setdefault(pair.root, set()).add(pair.opened)
    return out


def known(ctx: Context, provider: str, kind: str) -> dict[str, float]:
    """Measure if a search with rare words finds an earlier event.

    Args:
        ctx: The measure context.
        provider: The provider name.
        kind: ``prompt`` or ``reply``.

    Returns:
        The rank section of the sample.
    """
    refs = [
        (f"{provider}:{row[1]}:{row[2]}.{row[3]}", int(row[4]))
        for row in ctx.conn.execute(
            "SELECT s.session_root, s.thread_id, e.line, e.part, e.id"
            " FROM event e JOIN source s ON s.id=e.source_id"
            " WHERE s.provider=? AND s.thread_class='primary'"
            " AND s.origin='local' AND e.kind=? AND e.flags & 9 = 0",
            (provider, kind),
        )
        if ctx.keeps(provider, str(row[0]))
    ]
    ranks: list[int] = []
    picked = sample(refs, lambda item: item[0], ctx.limit)
    for ref, ident in picked:
        text = ctx.conn.execute(
            "SELECT text FROM event WHERE id=?", (ident,)
        ).fetchone()[0]
        hits = ctx.search(
            ctx.rare(str(text)),
            "/",
            "--kind",
            kind,
            "--all-projects",
            "--limit",
            str(HITS),
            "--until",
            ctx.now,
        )
        ranks.append(m.rank(hits, {ref}))
    return m.rank_section(ranks, CUTOFFS) | sizes(picked, refs)


def opened_after_search(
    ctx: Context, found: Sequence[Pair]
) -> dict[str, float]:
    """Measure if the replay of a search finds the ref that a session opened.

    Args:
        ctx: The measure context.
        found: The pairs of a provider.

    Returns:
        The rank section of the sample.
    """
    ranks: list[int] = []
    picked = sample(found, lambda item: item.ref, ctx.limit)
    for pair in picked:
        hits = ctx.search(
            pair.words,
            pair.cwd,
            *pair.flags,
            "--until",
            pair.ts,
            "--limit",
            str(HITS),
            "--current-session",
            pair.root,
        )
        ranks.append(m.rank(same_line(hits, pair.opened), {pair.opened}))
    return m.rank_section(ranks, CUTOFFS) | sizes(picked, found)


def top_hit(
    ctx: Context, session: Session, words: str
) -> dict[str, Any] | None:
    """Return the top earlier prompt or reply for a recall-on method.

    Args:
        ctx: The measure context.
        session: The session of the first prompt.
        words: The query.

    Returns:
        The top hit with its ``ref`` and ``snippet``, or None for no hit.
    """
    until = ("--until", session.start) if session.start else ()
    hits = ctx.hits(
        words,
        session.cwd,
        "--kind",
        "prompt,reply",
        "--limit",
        "1",
        *until,
        "--current-session",
        session.root,
    )
    return hits[0] if hits else None


def auto_recall(
    ctx: Context,
    sessions: Sequence[Session],
    opened: dict[str, set[str]],
    rare: bool,
) -> dict[str, float]:
    """Measure the top hit of a recall-on method for each first prompt.

    Args:
        ctx: The measure context.
        sessions: The first prompts of a provider.
        opened: The related session roots of each labelled session.
        rare: Search with the rare words, not the full prompt.

    Returns:
        The recall section of the sample.
    """
    labelled: list[bool | None] = []
    unlabelled: list[bool] = []
    picked = labelled_first(
        sessions,
        lambda item: item.ref,
        lambda item: item.root in opened,
        ctx.limit,
    )
    for session in picked:
        words = ctx.rare(session.text) if rare else session.text
        top = top_hit(ctx, session, words)
        if session.root not in opened:
            unlabelled.append(top is not None)
        elif top is None:
            labelled.append(None)
        else:
            found = ctx.session_of(str(top["ref"]))
            labelled.append(found in opened[session.root])
    population = sum(session.root in opened for session in sessions)
    return (
        m.auto_recall_section(labelled, unlabelled)
        | sizes(picked, sessions)
        | {"labelled_population": population}
    )


def cited_roots(
    conn: sqlite3.Connection, ids: Iterable[str]
) -> dict[str, set[str]]:
    """Map active knowledge items to the sessions that they cite.

    Args:
        conn: The read connection.
        ids: Knowledge IDs.

    Returns:
        The session roots of the threads that the current revision of each
        active item cites, in each evidence state. Other IDs get no key.
    """
    out: dict[str, set[str]] = {}
    for ident, root in conn.execute(
        "SELECT k.id, s.session_root FROM knowledge k"
        " LEFT JOIN knowledge_support ks ON ks.knowledge_id=k.id"
        " AND ks.revision=k.current_revision"
        " LEFT JOIN review_evidence r ON r.id=ks.evidence_id"
        " LEFT JOIN source s ON s.provider=r.provider"
        " AND s.thread_id=r.thread_id"
        " WHERE k.state='active' AND k.id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(set(ids))),),
    ):
        found = out.setdefault(str(ident), set())
        if root is not None:
            found.add(str(root))
    return out


def rated_labels(
    ctx: Context, blocks: Sequence[dict[str, Any]], provider: str
) -> dict[str, set[str]]:
    """Map each session with a useful start item to the sessions it cites.

    Args:
        ctx: The measure context.
        blocks: The resolved start blocks.
        provider: The provider name.

    Returns:
        The related session roots of each rated session in the split.
    """
    index = indexed_sessions(ctx.conn)
    cases: list[tuple[str, set[str]]] = []
    for block in blocks:
        if (
            block["provider"] != provider
            or block["session_status"] != "indexed"
        ):
            continue
        root = next(iter(index[provider, str(block["session"])]))
        if ctx.keeps(provider, root):
            useful = {
                str(item["id"])
                for item in block["items"]
                if item["assessment"]["rating"] == "useful"
            }
            cases.append((root, useful))
    ids = set[str]().union(*(useful for _, useful in cases))
    return m.rating_labels(cases, cited_roots(ctx.conn, ids))
