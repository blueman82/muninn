"""Ratings that AI sessions give to the items of their start block."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import Any, cast

from muninn.obs_log import START_CMD
from muninn.obs_sessions import AI_ACTOR, call_records, indexed_sessions
from muninn.query.answers import event_ref
from muninn.query.guard import guarded

RATINGS = ("useful", "noise", "uncertain", "unassessed")
SESSIONS_LIMIT = 50
_ITEM = re.compile(r"K_[0-9a-f]{32}")


def rating(rows: Iterable[sqlite3.Row], label: str) -> dict[str, Any]:
    """Take the first explicit rating of one label from assistant rows.

    Args:
        rows: Event rows in reading order, each with its source columns.
        label: The name after ``Memory`` in the rating line.

    Returns:
        ``rating`` alone when no row has a line. With a line, also the
        ``reason_preview`` and the ``ref`` of the reply.
    """
    pattern = re.compile(
        rf"Memory {label}:\s*(useful|noise|uncertain)(?![\w/|])"
        r"([^\n]{0,300})",
        re.I,
    )
    for row in rows:
        if row["role"] == "assistant" and not row["flags"] & 1:
            match = pattern.search(row["text"])
            if match:
                return {
                    "rating": match[1].lower(),
                    "reason_preview": match[2].strip(),
                    "ref": event_ref(row),
                }
    return {"rating": "unassessed"}


def tally(
    summary: dict[str, dict[str, int]], key: str, assessment: dict[str, Any]
) -> None:
    """Count one assessment under a provider or a memory ID.

    Args:
        summary: The counts so far. The call changes them.
        key: Provider or memory ID.
        assessment: A result of ``rating``.
    """
    ratings = summary.setdefault(key, dict.fromkeys(RATINGS, 0))
    ratings[assessment["rating"]] += 1


def start_blocks(home: Path) -> list[dict[str, Any]]:
    """Join the logged start blocks of each session, newest first.

    Args:
        home: Data directory.

    Returns:
        ``SESSIONS_LIMIT`` sessions at the maximum. Each entry has
        ``provider``, ``session``, ``at`` and ``items``.
    """
    found: dict[str, dict[str, Any]] = {}
    for call in call_records(home):
        actor, at, ids = (
            call.get(key) for key in ("actor", "at", "knowledge_ids")
        )
        if not (
            call.get("cmd") == START_CMD
            and isinstance(actor, str)
            and isinstance(at, int | float)
            and isinstance(ids, list)
        ):
            continue
        match = AI_ACTOR.fullmatch(actor)
        items = [
            item
            for item in cast("list[object]", ids)
            if isinstance(item, str) and _ITEM.fullmatch(item)
        ]
        if not match or not items:
            continue
        entry = found.setdefault(
            actor,
            {"provider": match[1], "session": match[2], "at": at, "items": {}},
        )
        entry["at"] = max(entry["at"], at)
        entry["items"] |= dict.fromkeys(items)
    newest = sorted(found.values(), key=lambda e: e["at"], reverse=True)
    return newest[:SESSIONS_LIMIT]


@guarded
def resolve_starts(
    conn: sqlite3.Connection, blocks: list[dict[str, Any]]
) -> dict[str, Any]:
    """Rate each start-block item from the replies of its session.

    Args:
        conn: Read connection.
        blocks: A result of ``start_blocks``.

    Returns:
        ``start_blocks``, each block with its ``session_status`` and rated
        ``items``, and ``start_assessments``, the counts of each provider.
        The counts leave out the items of unresolved sessions.
    """
    index = indexed_sessions(conn)
    entries: list[dict[str, Any]] = []
    summary: dict[str, dict[str, int]] = {}
    for block in blocks:
        provider = block["provider"]
        roots = index.get((provider, block["session"]), set[str]())
        replies: list[sqlite3.Row] = []
        if len(roots) == 1:
            # The primary agent got the block, so its replies come first.
            replies = conn.execute(
                "SELECT e.*, s.provider, s.thread_id FROM event e"
                " JOIN source s ON s.id=e.source_id WHERE s.provider=?"
                " AND s.origin='local'"
                " AND s.session_root=? AND e.kind='reply'"
                " AND s.thread_class IN ('primary','subagent')"
                " ORDER BY s.thread_class!='primary', e.ts, e.source_id,"
                " e.line, e.part",
                (provider, *roots),
            ).fetchall()
        items = [
            {"id": item, "assessment": rating(replies, item)}
            for item in block["items"]
        ]
        status = "indexed" if len(roots) == 1 else "unresolved"
        # The items of a lost session have no replies to rate.
        for item in items if status == "indexed" else []:
            tally(summary, provider, item["assessment"])
        entries.append(block | {"session_status": status, "items": items})
    return {"start_blocks": entries, "start_assessments": summary}


def start_ratings(conn: sqlite3.Connection, home: Path) -> dict[str, object]:
    """Count the ratings of the start-block items, with no text.

    Args:
        conn: Read connection.
        home: Data directory.

    Returns:
        ``sessions_limit``, ``sessions_read``, ``sessions_unresolved``,
        the four counts in ``by_provider`` and ``by_memory``, and
        ``unresolved_by_provider``, the item count of unresolved sessions.
    """
    resolved = resolve_starts(conn, start_blocks(home))
    blocks: list[dict[str, Any]] = resolved["start_blocks"]
    by_memory: dict[str, dict[str, int]] = {}
    unresolved: dict[str, int] = {}
    for block in blocks:
        if block["session_status"] == "unresolved":
            provider = block["provider"]
            count = unresolved.get(provider, 0) + len(block["items"])
            unresolved[provider] = count
            continue
        for item in block["items"]:
            tally(by_memory, item["id"], item["assessment"])
    return {
        "sessions_limit": SESSIONS_LIMIT,
        "sessions_read": len(blocks),
        "sessions_unresolved": sum(
            block["session_status"] == "unresolved" for block in blocks
        ),
        "by_provider": resolved["start_assessments"],
        "by_memory": by_memory,
        "unresolved_by_provider": unresolved,
    }
