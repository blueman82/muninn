"""AI sessions in the call logs: their records, sources and commands."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import cast

from muninn.obs_log import session_tag

AI_ACTOR = re.compile(r"(claude|codex):([\w-]{1,12})")
_SHOWN = 20
_NS = 10**9
LOOKUPS = frozenset(
    {
        "search",
        "open",
        "quote-check",
        "sessions",
        "session",
        "know list",
        "know show",
        "know search",
        "know context",
        "know unresolved",
    }
)


def call_records(home: Path) -> Iterator[dict[str, object]]:
    """Read both call logs, oldest first.

    Args:
        home: Data directory.

    Yields:
        Each line that holds a JSON object. A missing file and a torn or
        foreign line give nothing.
    """
    for name in ("calls.jsonl.1", "calls.jsonl"):
        try:
            text = (home / name).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            try:
                record: object = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(record, dict):
                yield cast("dict[str, object]", record)


def indexed_sessions(
    conn: sqlite3.Connection,
) -> dict[tuple[str, str], set[str]]:
    """Map the session tags of the call log to indexed sessions.

    Args:
        conn: Read connection.

    Returns:
        For each provider and tag, the ``session_root`` of every primary or
        subagent source whose thread or session gives that tag.
    """
    found: dict[tuple[str, str], set[str]] = {}
    for provider, thread, root in conn.execute(
        "SELECT provider, thread_id, session_root FROM source"
        " WHERE origin = 'local' AND thread_class IN ('primary', 'subagent')"
    ):
        for ident in (thread, root):
            found.setdefault((provider, session_tag(ident)), set()).add(root)
    return found


def _sessions_without_lookups(
    conn: sqlite3.Connection, start: float, lookups: dict[str, int]
) -> int:
    """Count the indexed AI sessions with no lookup since the log started.

    Args:
        conn: Read connection.
        start: Time of the oldest call record, in seconds.
        lookups: Lookup count of each session name of the call logs.

    Returns:
        The number of ``claude`` and ``codex`` sessions that pass three tests.
        The session has a primary source that is no fork replay. Its newest
        primary file change is at or after ``start``. Its name has no lookup.
    """
    rows = conn.execute(
        "SELECT provider, session_root FROM source"
        " WHERE origin = 'local' AND thread_class = 'primary'"
        " AND provider IN ('claude', 'codex')"
        " GROUP BY provider, session_root"
        " HAVING sum(replay_mode = 'none') > 0 AND max(mtime_ns) >= ?",
        (start * _NS,),
    )
    return sum(
        1
        for provider, root in rows
        if not lookups.get(f"{provider}:{session_tag(root)}")
    )


def ai_commands(conn: sqlite3.Connection, home: Path) -> dict[str, object]:
    """Count the muninn commands of each AI session in the call logs.

    Hook lines are not commands, and the commands of a learning run are not
    those of a session of the person.

    Args:
        conn: Read connection.
        home: Data directory.

    Returns:
        ``sessions_total``, ``sessions_with_lookups`` and the ``sessions``
        with the newest commands. Each entry counts its commands, its
        knowledge lookups and each command name.
        ``sessions_without_lookups`` counts the indexed sessions with no
        lookup that were active at or after the oldest call record.
    """
    index = indexed_sessions(conn)
    names: dict[str, dict[str, int]] = {}
    lasts: dict[str, float] = {}
    start: float | None = None
    for call in call_records(home):
        actor, cmd, at = call.get("actor"), call.get("cmd"), call.get("at")
        if not isinstance(at, int | float):
            continue
        # Each timed line shows that the log was on, also one of a person.
        start = at if start is None else min(start, at)
        if not (isinstance(actor, str) and isinstance(cmd, str)):
            continue
        match = AI_ACTOR.fullmatch(actor)
        if (
            not match
            or cmd.startswith("hook ")
            or call.get("learning") is True
        ):
            continue
        roots = index.get((match[1], match[2]), set[str]())
        if len(roots) == 1:
            actor = f"{match[1]}:{session_tag(next(iter(roots)))}"
        by = names.setdefault(actor, {})
        by[cmd] = by.get(cmd, 0) + 1
        lasts[actor] = max(lasts.get(actor, at), at)
    lookups = {
        actor: sum(n for cmd, n in by.items() if cmd in LOOKUPS)
        for actor, by in names.items()
    }
    newest = sorted(lasts, key=lambda a: lasts[a], reverse=True)
    return {
        "sessions_total": len(names),
        "sessions_with_lookups": sum(1 for n in lookups.values() if n),
        "sessions_without_lookups": (
            0
            if start is None
            else _sessions_without_lookups(conn, start, lookups)
        ),
        "sessions": [
            {
                "actor": actor,
                "commands": sum(names[actor].values()),
                "lookups": lookups[actor],
                "by_command": names[actor],
                "last_at": lasts[actor],
            }
            for actor in newest[:_SHOWN]
        ],
    }
