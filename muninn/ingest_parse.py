"""Ingest parsing: turn the new lines of one source into stored events.

Everything here runs inside the caller's write transaction; nothing commits.
A line is committed (its cursor and anchor recorded) only together with the
events it produced, which is what makes a resume after a crash exact.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, replace

from muninn import (
    classify,
    event_model,
    ingest_saved,
    scope,
    scrub_spans,
    scrub_store,
    store_text,
    tool_errors,
)
from muninn.erase_repeat import erased_spans
from muninn.ingest_lines import as_record, decode, lines
from muninn.ingest_model import PROVIDER, Record, Work
from muninn.ingest_state import Extra, dump_state, load_state
from muninn.platform_io import open_regular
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


def parse_source(
    conn: sqlite3.Connection,
    w: Work,
    source_id: int,
    start: ParseStart,
    scopes: dict[str | None, int],
    facts: scope.CommitFacts | None,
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
        facts: scope.CommitFacts | None,
    ) -> None:
        """Load resume state, line tombstones and the fork-prefix hashes."""
        self.conn = conn
        self.w = w
        self.source_id = source_id
        self.start = start
        self.scopes = scopes
        self.facts = facts
        self.provider = PROVIDER[w.name]
        self.state, self.pending, self.extra = load_state(start.saved, w.info)
        self.events_of = (
            classify.codex_events
            if self.provider == "codex"
            else classify.claude_events
        )
        self.tombs = {
            (r[0], r[1])
            for r in conn.execute(
                "SELECT line, line_sha256 FROM tombstone WHERE provider = ?"
                " AND level = 'line' AND thread_id = ? AND origin = 'local'",
                (self.provider, w.info.thread_id),
            )
        }
        self.erased = erased_events(
            conn, self.provider, w.info.thread_id, w.info.forked_from_id
        )
        # Lines erased before content tags existed leave only their hash.
        self.ancestor_lines = erased_ancestor_lines(
            conn, self.provider, w.info.thread_id, w.info.forked_from_id
        )
        self.scrubs = scrub_spans.load(conn)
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
            dump_state(self.state, self.pending, self.extra),
            self.skipped,
        )
        return ParseResult(progress, self.added, self.usage)

    def _line(self, number: int, begin: int, raw: bytes) -> None:
        """Record one line as an issue, skip it, or store its events."""
        digest = classify.record_hash(raw)
        self.anchor = (begin, digest)
        if (number, digest) in self.tombs:
            return  # an erased line never re-enters
        if self.extra.prefix_open and digest in self.ancestor_lines:
            # A byte-exact copy of an erased parent line: dropped without
            # ending the replayed prefix, or the copies after it would
            # be stored as the fork's own.
            return
        body = raw.rstrip(b"\r\n")
        here = f"{digest}:{number}"  # an equal line can keep its text
        spans = [
            span
            for subject in (digest, here)
            for span in self.scrubs.get((scrub_spans.LINE, subject), [])
        ]
        if spans:  # a scrub of this line: read the scrubbed line
            body = scrub_spans.apply_bytes(body, spans)
            # An erase after the scrub knows only the scrubbed line.
            scrubbed = classify.record_hash(body)
            if (number, scrubbed) in self.tombs:
                return
            if self.extra.prefix_open and scrubbed in self.ancestor_lines:
                return
        record = decode(body)
        keep = True
        if isinstance(record, str):
            self._issue(number, record)
        else:
            before = self.added
            keep = self._events(record, number, begin, digest)
            if self.erased and self.added == before:
                found = erased_spans(
                    self.conn, self.source_id, record, body, self.erased
                )
                if found:
                    spans += scrub_spans.originals(found, spans)
                    body = scrub_store.scrub_read(self.conn, here, raw, spans)
        if keep:
            store_text.add_line(self.conn, self.source_id, number, body)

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
            if ev.kind == "tool_output" and not self.w.tool_output:
                continue
            ev = self._whole(ev)
            replay = bool(ev.flags & classify.FLAG_REPLAY)
            if self.extra.prefix_open and not replay:
                replay = self._is_replay(ev)
                self.extra.prefix_open = replay
            if replay:  # the fork's copy of its parent's history
                if self._erased(ev):
                    keep = False
                    continue
                ev = replace(ev, flags=ev.flags | classify.FLAG_REPLAY)
            event_id = self._insert(ev, cwd, begin, digest)
            self.added += 1
            if ev.kind == "tool_call":
                self._note_call(ev, event_id)
        return keep

    def _whole(self, ev: classify.EventRec) -> classify.EventRec:
        """Give a preview event the whole text of its saved file."""
        if ev.kind != "tool_output":
            return ev
        text = ingest_saved.read_saved(self.w, ev, self.scrubs)
        return ev if text is None else replace(ev, text=text)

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
            event_tag(ev.role, ev.text) in self.erased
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
        if ev.kind == "tool_output" and ev.call_id:
            parent = self.pending.get(ev.call_id)
        return store_text.add_event(
            self.conn,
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
        if ev.flags & classify.FLAG_MARKER and classify.MUNINN_CALL.search(
            ev.text
        ):
            self.usage.calls += 1
            self.usage.last_ts = (
                max(self.usage.last_ts or "", ev.ts or "") or None
            )
            if self.provider == "codex" and ev.call_id:
                self.extra.muninn.add(ev.call_id)


def _count_output(record: Record, extra: Extra, usage: Usage) -> None:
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
