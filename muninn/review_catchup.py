"""Recover one checked indexed interval without replaying historical hooks."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from muninn import hook_learn, ingest, review_state, store
from muninn.knowledge_models import Provider
from muninn.obs_log import log_call
from muninn.obs_status import read_status, write_status
from muninn.review_activation import mark_history
from muninn.review_db import database
from muninn.review_models import ReviewPolicy
from muninn.review_parts import Admission, admit_parts
from muninn.review_progress import (
    pending_interval,
    require_transaction,
    source_admission,
    source_progress,
)
from muninn.review_read_budget import ReadBudget

# Catch-up leaves a session that got lines in this time to its hooks. A
# source also gets no second turn in this time without new lines.
QUIET_S = 3600.0
# The field of status.json with the time of the first catch-up.
_SINCE = "catch_up_since"


# The sources that can have lines that learning did not see.
_OPEN = (
    "FROM source s LEFT JOIN review_source r "
    "ON r.provider=s.provider AND r.thread_id=s.thread_id "
    "WHERE s.origin='local' AND s.provider IN ('codex','claude') "
    "AND s.status='active' AND s.thread_class='primary' "
    "AND s.replay_mode='none' AND s.parent_thread_id IS NULL "
    "AND s.forked_from_id IS NULL AND s.cursor_line>"
    "max(coalesce(r.eligible_line,0),coalesce(r.examined_line,0))"
)


@dataclass
class CatchUp:
    """Remember the turns of the sources while the poller runs."""

    since: float  # A source stored before this time stays with its hooks.
    after_id: int = 0
    due: float = 0.0
    # Source id to its last line and the time of its turn.
    turns: dict[int, tuple[int, float]] = field(
        default_factory=dict[int, tuple[int, float]]
    )


def begin(home: Path, now: float) -> CatchUp:
    """Start catch-up with the first session stored after its first run.

    The store does not hold this time. If ``status.json`` was lost, the time
    is ``now`` again, and the log tells how many sessions that leaves.

    Args:
        home: Data directory.
        now: Time to use when there was no run before.

    Returns:
        The state for ``catch_up``.
    """
    since = read_status(home).get(_SINCE)
    if not isinstance(since, float):
        since = now
        with closing(store.connect_ro(store.db_path(home))) as conn:
            left = conn.execute(
                f"SELECT count(*) {_OPEN} AND r.thread_id IS NULL "
                "AND s.first_seen<=?",
                (since,),
            ).fetchone()[0]
        write_status(home, {_SINCE: since})
        log_call(
            home, {"event": "review_catchup_started", "sessions_left": left}
        )
    return CatchUp(since)


def _native(
    conn: sqlite3.Connection, source: sqlite3.Row, budget: ReadBudget
) -> bool:
    """Reuse native hook identity checks without replaying an event."""
    root = ingest.default_roots().get(source["root"])
    if source["provider"] == "cursor" or root is None:
        raise ValueError("source_unavailable")
    verified = hook_learn.validated_source(
        conn,
        cast(Provider, source["provider"]),
        {
            "session_id": source["session_root"],
            "transcript_path": str((root / source["path"]).resolve()),
        },
        budget,
    )
    if verified["id"] != source["id"]:
        raise ValueError("source_unavailable")
    known = conn.execute(
        "SELECT 1 FROM review_source WHERE provider=? AND thread_id=?",
        (source["provider"], source["thread_id"]),
    ).fetchone()
    activated = conn.execute(
        "SELECT activated_at FROM review_control"
    ).fetchone()[0]
    saved = review_state.selection(conn)
    if (
        known
        or source["first_seen"] <= activated
        or (saved is not None and saved.mode == "all")
    ):
        return True
    # The first lines of a transcript can have no time, so use the index.
    new = conn.execute(
        "SELECT min(julianday(ts))>=julianday(?,'unixepoch') "
        "FROM event WHERE source_id=?",
        (activated, source["id"]),
    ).fetchone()[0]
    return bool(new)


def _admit(
    conn: sqlite3.Connection,
    source: sqlite3.Row,
    policy: ReviewPolicy,
    now: float,
    budget: ReadBudget,
) -> str | None:
    """Keep permanent denials examined without inventing successful work.

    Returns:
        The log event of a source that gets no request, else None.

    Raises:
        ValueError: If the source cannot be read now.
    """
    with source_admission(conn, now):
        try:
            eligible = _native(conn, source, budget)
        except ValueError as exc:
            if str(exc) != "source_unavailable":
                raise
            return "review_catchup_refused"
        if not eligible:
            mark_history(conn, source, now)
            return "review_catchup_history"
        source_progress(conn, source, now)
        found = pending_interval(
            conn, policy, now, source, budget=budget, recover=True
        )
        if found is not None:
            admit_parts(
                Admission(
                    conn, source, policy, "reconcile", now, skip_denied=True
                ),
                *found,
            )
    return None


def catch_up(
    conn: sqlite3.Connection,
    policy: ReviewPolicy,
    now: float,
    state: CatchUp,
) -> tuple[int, int | None]:
    """Give one indexed source a turn under the exact installed policy.

    A source that admission refuses does not hold up the sources after it.

    Args:
        conn: Caller-owned transaction.
        policy: Installed policy.
        now: Time of the turn.
        state: The turns before this one. It stays unchanged, because the
            commit can still fail.

    Returns:
        The last source id that this turn examined, and the last line of
        that source if it had the turn.
    """
    require_transaction(conn, now)
    if (
        conn.execute("SELECT activated_at FROM review_control").fetchone()[0]
        is None
    ):
        return state.after_id, None
    after_id, source = _pending_source(conn, now, state)
    if source is None:
        return after_id, None
    budget = ReadBudget(policy.max_input_bytes)
    home = Path(conn.execute("PRAGMA database_list").fetchone()[2]).parent
    conn.execute("SAVEPOINT review_catchup_source")
    try:
        event = _admit(conn, source, policy, now, budget)
        # A source without new lines gets a turn each hour, but one record.
        if event and state.turns.get(source["id"], (-1,))[0] != (
            source["cursor_line"]
        ):
            log_call(home, {"event": event})
    except (ValueError, OSError):
        conn.execute("ROLLBACK TO review_catchup_source")
        log_call(
            home,
            {
                "event": "review_enqueued",
                "accepted": False,
                "error_code": "unavailable",
                "recovery_gaps": 1,
            },
        )
    finally:
        conn.execute("RELEASE review_catchup_source")
    return source["id"], source["cursor_line"]


def _pending_source(
    conn: sqlite3.Connection, now: float, state: CatchUp
) -> tuple[int, sqlite3.Row | None]:
    """Skip a bounded batch of idle sources before reading one original."""
    after_id = state.after_id
    ids = conn.execute(
        "SELECT id FROM source WHERE origin='local' AND id>? "
        "ORDER BY id LIMIT 256",
        (after_id,),
    ).fetchall()
    if not ids and after_id:
        after_id = 0
        ids = conn.execute(
            "SELECT id FROM source WHERE origin='local' ORDER BY id LIMIT 256"
        ).fetchall()
    if not ids:
        return 0, None
    last = ids[-1][0]
    for source in conn.execute(
        f"SELECT s.* {_OPEN} AND s.id>? AND s.id<=? "
        "AND s.last_seen<? "
        "AND (r.thread_id IS NOT NULL OR s.first_seen>?) ORDER BY s.id",
        (after_id, last, now - QUIET_S, state.since),
    ):
        line, at = state.turns.get(source["id"], (-1, now))
        if source["cursor_line"] != line or now - at >= QUIET_S:
            return last, source
    return last, None


def catch_up_due(
    home: Path, policy: ReviewPolicy, now: float, state: CatchUp
) -> None:
    """Give one source a turn between closed writer transactions."""
    if now < state.due:
        return
    with database(home) as conn:
        state.after_id, line = catch_up(conn, policy, now, state)
    if line is not None:
        state.turns[state.after_id] = (line, now)
    state.due = now + 5.0
