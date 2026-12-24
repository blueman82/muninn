"""Plan an erase in an export bundle: which sessions and lines go (ADR 0034).

The plan reads the private working copy of the bundle store. It decides
which sources and lines are removed and tells, for a thread or an id, if it
belongs to removed or to kept data.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from muninn.erase_collect import collect_event, collect_match, collect_session
from muninn.erase_copies import collect_copies
from muninn.erase_inplace import plan_changes
from muninn.erase_select import (
    Keep,
    SelectError,
    find_session,
    kept_sessions,
    resolve_keep,
    resolve_origin,
    session_known,
    sessions_of,
    tail_origin,
)
from muninn.erase_target import Change, Target
from muninn.origin import LOCAL, join, of_id

__all__ = ["BundleRequest", "Plan", "make_plan"]


@dataclass(frozen=True)
class BundleRequest:
    """The selectors of one erase in a bundle."""

    session: str | None = None
    event_ref: str | None = None
    match: str | None = None
    origin: str | None = None
    keep: Keep = field(default_factory=Keep)


@dataclass
class Plan:
    """What an erase in a bundle removes, and how to tell removed data.

    Attributes:
        mode: ``keep``, ``session``, ``event``, ``match`` or ``origin``.
        match: The match text, for the mode ``match``.
        origin: The origin id of ``--origin``, or None.
        sources: Ids of the removed sources.
        lines: The removed (source id, line) pairs.
        events: Ids of the removed events of the lines.
        changes: The erased text in the raw lines that stay.
        by_thread: The source id of each (provider, thread id with origin).
        kept_ids: (origin, provider, id) of each session and thread kept.
        gone_ids: (origin, provider, id) of each session and thread removed.
        session: The full session id, for the mode ``session``.
        stored: False when no session or tombstone has that session id.
    """

    mode: str
    match: str | None = None
    origin: str | None = None
    session: str | None = None
    stored: bool = True
    sources: set[int] = field(default_factory=set[int])
    lines: set[tuple[int, int]] = field(default_factory=set[tuple[int, int]])
    events: list[int] = field(default_factory=list[int])
    changes: list[Change] = field(default_factory=list[Change])
    by_thread: dict[tuple[str, str], int] = field(
        default_factory=dict[tuple[str, str], int]
    )
    kept_ids: set[tuple[str, str, str]] = field(
        default_factory=set[tuple[str, str, str]]
    )
    gone_ids: set[tuple[str, str, str]] = field(
        default_factory=set[tuple[str, str, str]]
    )

    @property
    def keeps(self) -> bool:
        """Tell whether the plan removes all that is not kept."""
        return self.mode == "keep"

    def _filtered_out(self, owner: str) -> bool:
        """Tell whether a keep erase leaves the data of this origin alone."""
        return self.keeps and self.origin is not None and owner != self.origin

    def removed_thread(self, provider: str, thread: str) -> bool:
        """Tell whether a thread (with its ``@ORIGIN`` end) is removed.

        Args:
            provider: The provider of the thread.
            thread: The thread id, with the origin end of imported data.

        Returns:
            True if the thread belongs to removed data.
        """
        found = self.by_thread.get((provider, thread))
        if found is not None:
            return found in self.sources
        owner = of_id(thread)
        if self.mode == "origin":
            return owner == self.origin
        return self.keeps and not self._filtered_out(owner)

    def kept_thread(self, provider: str, thread: str) -> bool:
        """Tell whether a thread names a source that stays."""
        found = self.by_thread.get((provider, thread))
        return found is not None and found not in self.sources

    def removed_name(self, owner: str, provider: str, ident: str) -> bool:
        """Tell whether a tombstone naming a session or thread goes.

        Args:
            owner: The origin of the tombstone.
            provider: The provider of the tombstone.
            ident: The session id or thread id that it names.

        Returns:
            True for a tombstone of removed data. A keep erase also removes
            each tombstone that names no kept session or thread.
        """
        if self.mode == "origin" and owner == self.origin:
            return True
        if self.keeps:
            kept = (owner, provider, ident) in self.kept_ids
            return not (kept or self._filtered_out(owner))
        return (owner, provider, ident) in self.gone_ids

    def knowledge_origin(self, ident: str) -> bool:
        """Tell whether a keep erase looks at this knowledge entry."""
        return not self._filtered_out(of_id(ident))


def _index(conn: sqlite3.Connection, plan: Plan) -> None:
    """Fill the thread map and the kept and removed ids from the sources."""
    for row in conn.execute(
        "SELECT id, provider, thread_id, session_root, origin FROM source"
    ):
        key = (row["provider"], join(row["thread_id"], row["origin"]))
        plan.by_thread[key] = row["id"]
        ids = {
            (row["origin"], row["provider"], row["thread_id"]),
            (row["origin"], row["provider"], row["session_root"]),
        }
        if row["id"] in plan.sources:
            plan.gone_ids |= ids
        else:
            plan.kept_ids |= ids


def _lines(target: Target, plan: Plan) -> None:
    """Take the lines, the events and the sources of a collected target."""
    plan.lines = set(target.lines)
    plan.events = list(target.events)
    if plan.mode == "session":
        plan.sources = set(target.sources)


def _gone(
    conn: sqlite3.Connection, sessions: set[tuple[str, str]]
) -> set[int]:
    """Return the ids of the sources of the given sessions."""
    return {
        row["id"]
        for row in conn.execute("SELECT id, origin, session_root FROM source")
        if (row["origin"], row["session_root"]) in sessions
    }


def make_plan(conn: sqlite3.Connection, request: BundleRequest) -> Plan:
    """Plan the erase of one request on the store of a bundle.

    Args:
        conn: Connection to the working copy, with ``sqlite3.Row`` rows.
        request: The selectors.

    Returns:
        The plan.

    Raises:
        SelectError: If a selector or ``--origin`` is wrong. A session id
            is too short, fits no session or fits two or more sessions.
        ValueError: If a selector is malformed.
        LookupError: If an event ref matches nothing.
    """
    origin = (
        None
        if request.origin is None
        else resolve_origin(conn, request.origin)
    )
    if origin == LOCAL:
        raise SelectError("origin_local")
    target = Target()
    if request.keep:
        plan = Plan("keep", origin=origin)
        keep = resolve_keep(conn, request.keep, origin)
        kept = kept_sessions(conn, keep, origin)
        plan.sources = _gone(conn, sessions_of(conn, origin) - kept)
    elif request.session is not None:
        owner, root = find_session(conn, request.session, origin, strict=True)
        session = join(root, owner)
        stored = session_known(conn, session)
        plan = Plan("session", origin=origin, session=session, stored=stored)
        collect_session(conn, target, session)
    elif request.event_ref is not None:
        base, owner = tail_origin(request.event_ref, origin)
        plan = Plan("event", origin=origin)
        collect_event(conn, target, join(base, owner))
    elif request.match is not None:
        plan = Plan("match", match=request.match, origin=origin)
        collect_match(conn, target, request.match, origin)
    else:
        plan = Plan("origin", origin=origin)
        plan.sources = _gone(conn, sessions_of(conn, origin))
    collect_copies(conn, target, {})
    _lines(target, plan)
    plan.changes = plan_changes(
        conn,
        target.content,
        events=plan.events,
        lines=plan.lines,
        sources=plan.sources,
    )
    _index(conn, plan)
    return plan
