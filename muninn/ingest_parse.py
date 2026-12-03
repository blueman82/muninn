"""Ingest parsing: turn the new lines of one source into stored events.

Everything here runs inside the caller's write transaction; nothing commits.
A line is committed (its cursor and anchor recorded) only together with the
events it produced, which is what makes a resume after a crash exact.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TypedDict, cast

from muninn import classify, event_model, scope, store_text, tool_errors
from muninn.ingest_lines import as_record, decode, lines
from muninn.ingest_model import PROVIDER, Record, Work
from muninn.platform_io import open_regular
from muninn.tombstone_key import key_for
from muninn.tombstones import (
    erased_ancestor_lines,
    erased_events,
    event_digests,
    event_tag,
    role_digest,
)

__all__ = [
    "ParseResult",
    "ParseStart",
    "Progress",
    "Usage",
    "parse_source",
]

type Cursor = tuple[int, int]  # (byte offset, line number) after a line
type Anchor = tuple[int | None, str | None]  # (offset, hash) of a line
type CallPair = tuple[str, str | None]  # (originating call id, tool name)


@dataclass
class Usage:
    """Counts of muninn's own use, read at ingest and never storing text.

    Attributes:
        calls: Tool calls that invoke muninn.
        errors: Codex outputs of a muninn call that reported a failed exit.
        last_ts: Timestamp of the latest muninn call seen.
    """

    calls: int = 0
    errors: int = 0
    last_ts: str | None = None


@dataclass(frozen=True)
class Progress:
    """What a source row records about how far parsing got.

    Attributes:
        cursor: (byte offset, line number) just past the last whole line.
        anchor: (offset, hash) of the last committed line, used to detect a
            rewritten file on the next pass.
        state: JSON resume state for the next append pass, or None.
        skipped: Lines recorded as source issues.
    """

    cursor: Cursor
    anchor: Anchor
    state: str | None
    skipped: int


@dataclass(frozen=True)
class ParseStart:
    """Where parsing of a source begins.

    Attributes:
        cursor: (byte offset, line number) to resume from; (0, 0) is new.
        anchor: The previous anchor, kept if no new line is read.
        saved: The previous JSON resume state, or None.
        parent_id: Source id of the parent thread of an old-format fork.
    """

    cursor: Cursor
    anchor: Anchor
    saved: str | None
    parent_id: int | None

    @classmethod
    def from_source(
        cls, prior: sqlite3.Row | None, parent_id: int | None
    ) -> ParseStart:
        """Return a source's saved parse cursor, or the file start."""
        if prior is None:
            return cls((0, 0), (None, None), None, parent_id)
        return cls(
            (prior["cursor_bytes"], prior["cursor_line"]),
            (prior["anchor_offset"], prior["anchor_sha256"]),
            prior["parse_state"],
            parent_id,
        )


@dataclass(frozen=True)
class ParseResult:
    """The outcome of parsing one source.

    Attributes:
        progress: Cursor, anchor, state and skipped count to commit.
        added: Events inserted.
        usage: muninn usage counts found in the new lines.
    """

    progress: Progress
    added: int
    usage: Usage


class _SavedState(TypedDict, total=False):
    """The JSON that `_dump_state` writes and `_load_state` reads back."""

    cwd: str | None
    calls: dict[str, list[str | None]]
    cells: dict[str, list[str | None]]
    prefix_open: bool
    muninn: list[str]
    pending: dict[str, int]


@dataclass
class _Extra:
    """Resume fields that belong to ingest, not to classify."""

    prefix_open: bool
    muninn: set[str]  # call ids of muninn calls still awaiting their output


def parse_source(
    conn: sqlite3.Connection,
    w: Work,
    source_id: int,
    start: ParseStart,
    scopes: dict[str | None, int],
    facts: scope.CommitFacts,
) -> ParseResult:
    """Classify and insert the new lines of one source.

    Args:
        conn: Connection inside the source's open write transaction.
        w: The source being written.
        source_id: Its source row id.
        start: Where to begin reading.
        scopes: Cache of cwd to scope id, shared across sources of a pass.
        facts: Invocation-local Git observations; misses interrupt the pass.

    Returns:
        The progress to commit and the counts gathered.
    """
    return _SourceParser(conn, w, source_id, start, scopes, facts).run()


class _SourceParser:
    """Parses one source's new lines; holds the per-source mutable state."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        w: Work,
        source_id: int,
        start: ParseStart,
        scopes: dict[str | None, int],
        facts: scope.CommitFacts,
    ) -> None:
        """Load resume state, line tombstones and the fork-prefix hashes."""
        self.conn = conn
        self.w = w
        self.source_id = source_id
        self.start = start
        self.scopes = scopes
        self.facts = facts
        self.provider = PROVIDER[w.name]
        self.state, self.pending, self.extra = _load_state(start.saved, w.info)
        self.events_of = (
            classify.codex_events
            if self.provider == "codex"
            else classify.claude_events
        )
        self.tombs = {
            (r[0], r[1])
            for r in conn.execute(
                "SELECT line, line_sha256 FROM tombstone WHERE provider = ?"
                " AND level = 'line' AND thread_id = ?",
                (self.provider, w.info.thread_id),
            )
        }
        self.erased = erased_events(
            conn, self.provider, w.info.thread_id, w.info.forked_from_id
        )
        self.key = key_for(conn)
        # Lines erased before content tags existed leave only their hash.
        self.ancestor_lines = erased_ancestor_lines(
            conn, self.provider, w.info.thread_id, w.info.forked_from_id
        )
        self.prefix = (
            event_digests(conn, start.parent_id)
            if self.extra.prefix_open
            else set[bytes]()
        )
        # An old fork whose parent has no events has no prefix to skip.
        # Also a replay when an erase removed the parent's copy of it.
        replay = bool(self.prefix) or (
            bool(self.erased or self.ancestor_lines)
            and w.info.forked_from_id is not None
        )
        self.extra.prefix_open = replay and self.extra.prefix_open
        self.added = 0
        self.skipped = 0
        self.usage = Usage()
        self.cursor = start.cursor
        self.anchor = start.anchor

    def run(self) -> ParseResult:
        """Read every whole line from the start cursor to the end of file."""
        with open_regular(self.w.path, expected=self.w.st) as handle:
            handle.seek(self.start.cursor[0])
            for number, begin, end, raw in lines(handle, *self.start.cursor):
                # Advance the cursor for every whole line, usable or not, so
                # a bad line is skipped once and never re-read.
                self.cursor = (end, number)
                self._line(number, begin, raw)
        progress = Progress(
            self.cursor,
            self.anchor,
            _dump_state(self.state, self.pending, self.extra),
            self.skipped,
        )
        return ParseResult(progress, self.added, self.usage)

    def _line(self, number: int, begin: int, raw: bytes | None) -> None:
        """Record one line as an issue, skip it, or store its events."""
        if raw is None:
            self._issue(number, "line_too_large")
            return
        digest = classify.record_hash(raw)
        self.anchor = (begin, digest)
        if (number, digest) in self.tombs:
            return  # an erased line never re-enters
        if self.extra.prefix_open and digest in self.ancestor_lines:
            # A byte-exact copy of an erased parent line: dropped without
            # ending the replayed prefix, or the copies after it would
            # be stored as the fork's own.
            return
        record = decode(raw)
        keep = True
        if isinstance(record, str):
            self._issue(number, record)
        else:
            keep = self._events(record, number, begin, digest)
        if keep:
            store_text.add_line(
                self.conn,
                self.key,
                self.source_id,
                number,
                raw.rstrip(b"\r\n"),
            )

    def _events(
        self, record: Record, number: int, begin: int, digest: str
    ) -> bool:
        """Store the events of one record.

        Returns:
            False when the line replays erased content, so the archive
            must not keep it.
        """
        found = self.events_of(record, number, self.state)
        if self.provider == "codex":
            _count_output(record, self.extra, self.usage)
        cwd = classify.cwd_of(record, self.state)
        keep = True
        for ev in found:
            if self.extra.prefix_open:
                if self._is_replay(ev):
                    keep = keep and not self._erased(ev)
                    continue  # the fork's copy of its parent's history
                self.extra.prefix_open = False
            event_id = self._insert(ev, cwd, begin, digest)
            self.added += 1
            if ev.kind == "tool_call":
                self._note_call(ev, event_id)
        return keep

    def _is_replay(self, ev: classify.EventRec) -> bool:
        """Tell whether an event copies the parent's (maybe erased) history.

        Erased content is matched only here, in a fork's replayed prefix, so
        a later identical turn of the user's own stays.

        Returns:
            True for a replayed copy.
        """
        return role_digest(ev.role, ev.text) in self.prefix or self._erased(ev)

    def _erased(self, ev: classify.EventRec) -> bool:
        """Tell whether an event holds content that an erase removed."""
        return bool(self.erased) and (
            event_tag(self.key, ev.role, ev.text) in self.erased
        )

    def _issue(self, number: int, code: str) -> None:
        """Record a code (never the line's text) for an unusable line."""
        self.conn.execute(
            "INSERT OR REPLACE INTO source_issue(source_id, line, at,"
            " code) VALUES (?, ?, ?, ?)",
            (self.source_id, number, time.time(), code),
        )
        self.skipped += 1

    def _insert(
        self, ev: classify.EventRec, cwd: str | None, begin: int, digest: str
    ) -> int:
        """Insert one event and return its id."""
        if cwd not in self.scopes:
            # The commit hint lets a deleted cwd resolve to its repo.
            self.scopes[cwd] = scope.scope_id(
                self.conn,
                cwd or "",
                self.w.info.commit_hash,
                commit_facts=self.facts,
            )
        parent = None
        if ev.kind == "tool_error" and ev.call_id:
            parent = self.pending.get(ev.call_id)
        return store_text.add_event(
            self.conn,
            self.key,
            {
                "source_id": self.source_id,
                "line": ev.line,
                "part": ev.part,
                "byte_offset": begin,
                "line_sha256": digest,
                "seq": ev.seq,
                "ts": ev.ts,
                "role": ev.role,
                "kind": ev.kind,
                "tag": ev.tag,
                "scope_id": self.scopes[cwd],
                "cwd": cwd,
                "parent_event_id": parent,
                "flags": ev.flags,
            },
            ev.text,
        )

    def _note_call(self, ev: classify.EventRec, event_id: int) -> None:
        """Remember a tool_call for linking and count calls that run muninn."""
        if ev.call_id:
            self.pending[ev.call_id] = event_id
        # ponytail: the muninn test runs on the 4 KiB-capped text; a call whose
        # muninn word sits later is not counted.
        if ev.flags & classify.FLAG_MARKER and classify.MUNINN_CALL.search(
            ev.text
        ):
            self.usage.calls += 1
            self.usage.last_ts = (
                max(self.usage.last_ts or "", ev.ts or "") or None
            )
            if self.provider == "codex" and ev.call_id:
                self.extra.muninn.add(ev.call_id)


def _count_output(record: Record, extra: _Extra, usage: Usage) -> None:
    """Count a failed exit of a muninn call's output; the output is not kept.

    classify skips the output text itself (its call invokes muninn), so the
    exit status is read here and only the count survives.
    """
    payload = as_record(record.get("payload"))
    if record.get("type") != "response_item" or payload is None:
        return
    call_id = payload.get("call_id")
    if call_id not in extra.muninn or payload.get("type") not in (
        "function_call_output",
        "custom_tool_call_output",
    ):
        return
    extra.muninn.discard(call_id)
    output = payload.get("output")
    # ponytail: an exec cell still running reports later through wait();
    # only its first output is read here.
    text = output if isinstance(output, str) else event_model.join_text(output)
    exits = tool_errors.EXIT_CODE.findall(text)
    if text.startswith("Script failed") or any(
        int(a or b) != 0 for a, b in exits
    ):
        usage.errors += 1


def _pairs(raw: Mapping[str, list[str | None]]) -> dict[str, CallPair]:
    """Rebuild classify's (origin, tool) pairs from their JSON arrays."""
    # JSON has no tuple type: _dump_state wrote each pair as a 2-element
    # array, which classify expects back as a tuple.
    return {k: cast(CallPair, tuple(v)) for k, v in raw.items()}


def _load_state(
    saved: str | None, info: classify.ThreadInfo
) -> tuple[classify.CodexState, dict[str, int], _Extra]:
    """Rebuild the classify state, the pending-call map and ingest's own.

    Returns:
        (classify state, call id to event id of unlinked tool calls, extra
        resume fields).
    """
    data: _SavedState = json.loads(saved) if saved else {}
    state = classify.CodexState(
        cwd=data.get("cwd"),
        replay_before=info.replay_before,
        thread_class=info.thread_class,
        calls=_pairs(data.get("calls", {})),
        cells=_pairs(data.get("cells", {})),
    )
    extra = _Extra(
        prefix_open=data.get("prefix_open", True),
        muninn=set(data.get("muninn", ())),
    )
    return state, data.get("pending", {}), extra


def _dump_state(
    state: classify.CodexState, pending: dict[str, int], extra: _Extra
) -> str:
    """Return the JSON a later append pass needs to resume this source.

    Linked entries are pruned: a call id stays only while classify can
    still route an output to it, which bounds the state's growth on a long
    transcript.
    """
    live = {origin for origin, _ in state.calls.values()}
    live |= {origin for origin, _ in state.cells.values()}
    return json.dumps(
        {
            "cwd": state.cwd,
            "thread_class": state.thread_class,
            "replay_before": state.replay_before,
            "calls": state.calls,
            "cells": state.cells,
            "pending": {c: e for c, e in pending.items() if c in live},
            "prefix_open": extra.prefix_open,
            "muninn": sorted(extra.muninn & set(state.calls)),
        },
        sort_keys=True,
    )
