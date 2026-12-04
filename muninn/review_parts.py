"""Split the new lines of a session into parts that one run can read.

A part holds at most `MAX_OWNER` prompts, one mapped scope, and at most the
safe limit of original bytes. ADR 0026 gives each part its
own read budget. Muninn skips a single record that does not fit. It also
skips lines with no indexed event that do not fit before the next indexed
line. In catch-up it skips a part with a line that did not parse. Each such
skip gets one content-free `review_skipped` log record.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from muninn import ingest
from muninn.knowledge_models import Scope
from muninn.obs_log import log_call
from muninn.platform_io import open_regular
from muninn.review_evidence_models import EvidenceWindow, SourceRef
from muninn.review_models import RequestView, ReviewPolicy
from muninn.review_progress import mark_eligible, unsuppressed_window
from muninn.review_read_budget import EvidenceLimitError, ReadBudget
from muninn.review_requests import enqueue_review

MAX_OWNER = 20
# Under the record grant of one read, which counts each line.
MAX_LINES = 4000
_DENIED = frozenset({"rejected_scope", "evidence_erased"})


def safe_limit(max_input_bytes: int) -> int:
    """Return the charged-byte bound of one part under the policy limit.

    `_verify` charges a window about twice, and each pass may read up to
    8191 bytes more. Tiny limits fall back to a quarter of the limit.

    Args:
        max_input_bytes: The policy read limit.

    Returns:
        The largest byte count a part may charge.
    """
    return max((max_input_bytes - 2 * 8192) // 2, max_input_bytes // 4)


@dataclass(frozen=True)
class _Line:
    """Describe one indexed line as far as splitting needs it."""

    number: int
    sha256: str
    scope: str | None
    prompts: int
    start: int
    end: int
    # Where the unindexed records before this line start.
    after: int
    # The line must stand alone: admission refuses it, not its neighbours.
    alone: bool


@dataclass(frozen=True)
class Admission:
    """Hold what each part of one admission shares.

    ``skip_denied`` passes over a refused part and goes on with later parts.
    The causes are a refused scope, an erased line or a parse failure.
    """

    conn: sqlite3.Connection
    source: sqlite3.Row
    policy: ReviewPolicy
    trigger: str
    now: float
    task: str | None = None
    skip_denied: bool = False


def _ends(source: sqlite3.Row, starts: list[int], safe: int) -> list[int]:
    """Find where each record ends, reading at most one byte past ``safe``.

    The next indexed offset would add the unindexed records between. If the
    read fails, each record is empty, and admission names the cause.

    Args:
        source: Source of the records.
        starts: Byte offset of each record.
        safe: Byte limit of one part.

    Returns:
        The end offset of each record.
    """
    root = ingest.default_roots().get(source["root"])
    if root is None:
        return starts
    ends: list[int] = []
    try:
        with open_regular(root / source["path"], root=root) as handle:
            for start in starts:
                handle.seek(start)
                ends.append(start + len(handle.readline(safe + 1)))
    except (OSError, ValueError):
        return starts
    return ends


def _head(
    conn: sqlite3.Connection, source: sqlite3.Row, first: int, fallback: int
) -> int:
    """Find the byte offset of a physical line, which may have no event.

    Args:
        conn: Open store.
        source: Source of the line.
        first: Physical line.
        fallback: Offset to give when the read of the file fails.

    Returns:
        The offset where line ``first`` starts.
    """
    if first == 1:
        return 0
    known = conn.execute(
        "SELECT line,byte_offset FROM event WHERE source_id=? AND line<? "
        "ORDER BY line DESC LIMIT 1",
        (source["id"], first),
    ).fetchone()
    number, offset = known or (1, 0)
    root = ingest.default_roots().get(source["root"])
    if root is None:
        return fallback
    try:
        with open_regular(root / source["path"], root=root) as handle:
            handle.seek(offset)
            for _ in range(first - number):
                # Bounded reads keep one large record out of memory.
                while chunk := handle.readline(65_536):
                    if chunk.endswith(b"\n"):
                        break
            return handle.tell()
    except (OSError, ValueError):
        return fallback


def _lines(
    conn: sqlite3.Connection,
    source: sqlite3.Row,
    first: int,
    last: int,
    safe: int,
) -> list[_Line]:
    """Read the indexed lines of an interval in order."""
    rows = conn.execute(
        "SELECT e.line,e.line_sha256,min(e.byte_offset) AS start,"
        "count(DISTINCT sc.key) AS scopes,min(sc.key) AS key,"
        "min(sc.kind) AS kind,sum(e.kind='prompt') AS prompts "
        "FROM event e JOIN scope sc ON sc.id=e.scope_id "
        "WHERE e.source_id=? AND e.line BETWEEN ? AND ? "
        "GROUP BY e.line ORDER BY e.line",
        (source["id"], first, last),
    ).fetchall()
    bad = {
        row[0]
        for row in conn.execute(
            "SELECT line FROM tombstone WHERE provider=? AND thread_id=? "
            "AND origin='local' AND level='line' "
            "AND line BETWEEN ? AND ? "
            "UNION SELECT line FROM source_issue "
            "WHERE source_id=? AND line BETWEEN ? AND ?",
            (
                source["provider"],
                source["thread_id"],
                first,
                last,
                source["id"],
                first,
                last,
            ),
        )
    }
    # Imported Cursor records have no byte offsets.
    jsonl = source["provider"] != "cursor"
    starts = [row["start"] for row in rows]
    ends = _ends(source, starts, safe) if jsonl else starts
    output: list[_Line] = []
    previous = first - 1
    after = _head(conn, source, first, starts[0]) if jsonl and rows else 0
    for row, end in zip(rows, ends, strict=True):
        output.append(
            _Line(
                row["line"],
                row["line_sha256"],
                None if row["kind"] == "global" else row["key"],
                row["prompts"],
                row["start"] if jsonl else 0,
                end if jsonl else 0,
                after,
                row["scopes"] > 1
                or any(previous < n <= row["line"] for n in bad),
            )
        )
        previous = row["line"]
        after = output[-1].end
    return output


def _split(
    lines: Sequence[_Line], first: int, safe: int
) -> list[tuple[int, list[_Line]]]:
    """Pack lines into as few parts as the limits allow, in order.

    Args:
        lines: Indexed lines of the interval.
        first: First physical line of the interval.
        safe: Byte limit of one part.

    Returns:
        Each part's first physical line and its indexed lines.
    """
    parts: list[tuple[int, list[_Line]]] = []
    prompts = 0
    base = 0
    for line in lines:
        if parts:
            start, held = parts[-1]
            if not (
                line.alone
                or held[-1].alone
                or line.scope != held[-1].scope
                or prompts + line.prompts > MAX_OWNER
                or line.number - start >= MAX_LINES
                or line.end - base > safe
            ):
                held.append(line)
                prompts += line.prompts
                continue
            first = held[-1].number + 1
        parts.append((first, [line]))
        prompts = line.prompts
        # Line 1 begins at offset 0, also when it has no indexed event.
        base = 0 if first == 1 else line.start
    return parts


def _examine(job: Admission, last: int) -> None:
    """Count the lines up to ``last`` as examined, with no request."""
    job.conn.execute(
        "UPDATE review_source SET examined_line=max(examined_line,?),"
        "updated_at=? WHERE provider=? AND thread_id=?",
        (last, job.now, job.source["provider"], job.source["thread_id"]),
    )


def _skip(job: Admission, first: int, last: int, code: str) -> None:
    """Keep the skipped lines examined and log the skip."""
    _examine(job, last)
    home = Path(job.conn.execute("PRAGMA database_list").fetchone()[2]).parent
    log_call(
        home,
        {
            "event": "review_skipped",
            "error_code": code,
            "skipped_lines": last - first + 1,
        },
    )


def _window(
    job: Admission, first: int, lines: Sequence[_Line]
) -> EvidenceWindow:
    """Name the physical interval of one part."""
    return EvidenceWindow(
        source=SourceRef(
            provider=job.source["provider"],
            thread_id=job.source["thread_id"],
        ),
        from_line=first,
        through_line=lines[-1].number,
        boundary_hash=lines[-1].sha256,
    )


def _enqueue(
    job: Admission, window: EvidenceWindow, scope: Scope
) -> RequestView | None:
    """Admit one part under its own budget, or undo the attempt.

    Args:
        job: The admission.
        window: The part.
        scope: Mapped scope of the part.

    Returns:
        The request, or None when it cancels an interval.

    Raises:
        ValueError: If admission refuses the part.
    """
    if job.trigger != "explicit":
        permitted = unsuppressed_window(job.conn, window)
        if permitted is None:
            mark_eligible(job.conn, window, job.now)
            return None
        window = permitted
    job.conn.execute("SAVEPOINT review_part")
    try:
        return enqueue_review(
            job.conn,
            window,
            scope,
            job.policy,
            job.trigger,
            job.now,
            budget=ReadBudget(job.policy.max_input_bytes),
        )
    except ValueError:
        job.conn.execute("ROLLBACK TO review_part")
        raise
    finally:
        job.conn.execute("RELEASE review_part")


def _admit(
    job: Admission, first: int, lines: list[_Line]
) -> list[RequestView]:
    """Admit a part, splitting it again while it passes a read limit."""
    safe = safe_limit(job.policy.max_input_bytes)
    window = _window(job, first, lines)
    scope = Scope(project_id=lines[0].scope, task=job.task)
    if len(lines) == 1 and lines[0].end - lines[0].start > safe:
        _skip(job, lines[0].number, lines[0].number, "evidence_byte_limit")
        return []
    try:
        request = _enqueue(job, window, scope)
    except ValueError as exc:
        if str(exc) != "evidence_limit":
            raise
        lead = lines[0].number > first and (
            len(lines) == 1 or lines[0].end - lines[0].after > safe
        )
        if len(lines) > 1 and not lead:
            half = len(lines) // 2
            return _admit(job, first, lines[:half]) + _admit(
                job, lines[half - 1].number + 1, lines[half:]
            )
        limit = (
            exc.code
            if isinstance(exc, EvidenceLimitError)
            else "evidence_limit"
        )
        if lead:
            _skip(job, first, lines[0].number - 1, limit)
            return _admit(job, lines[0].number, lines)
        _skip(job, window.from_line, window.through_line, limit)
        return []
    return [] if request is None else [request]


def _take_waiting(
    conn: sqlite3.Connection, source: sqlite3.Row, first: int
) -> int:
    """Join parts that never ran to the new lines that follow them.

    Args:
        conn: Caller-owned transaction.
        source: Source of the new lines.
        first: First new line.

    Returns:
        The first line to split, which may now be earlier.
    """
    while True:
        row = conn.execute(
            "SELECT id,from_line FROM review_request r WHERE provider=? "
            "AND thread_id=? AND through_line=? AND state='pending' "
            "AND candidate_id IS NULL AND cancel_code IS NULL "
            "AND trigger IN ('hook','reconcile') AND NOT EXISTS("
            "SELECT 1 FROM review_attempt a WHERE a.request_id=r.id) "
            "AND NOT EXISTS(SELECT 1 FROM review_input i "
            "WHERE i.request_id=r.id)",
            (source["provider"], source["thread_id"], first - 1),
        ).fetchone()
        if row is None:
            return first
        conn.execute("DELETE FROM review_request WHERE id=?", (row["id"],))
        first = row["from_line"]


def _pass_over(
    job: Admission, first: int, lines: list[_Line]
) -> list[RequestView]:
    """Admit a part, or pass over what a lasting cause refuses.

    Args:
        job: The admission.
        first: First physical line of the part.
        lines: Indexed lines of the part.

    Returns:
        The requests of the part.

    Raises:
        ValueError: If the cause can end later, or ``skip_denied`` is off.
    """
    try:
        return _admit(job, first, lines)
    except ValueError as exc:
        code = str(exc)
        broken = code == "incomplete_window"
        if not job.skip_denied or not (broken or code in _DENIED):
            raise
        indexed = lines[0].number
        # The cause can be in the lines before the first indexed one.
        if indexed > first and code != "rejected_scope":
            if broken:
                _skip(job, first, indexed - 1, "rejected_evidence")
            return _pass_over(job, indexed, lines)
        if broken:
            _skip(job, first, lines[-1].number, "rejected_evidence")
        else:
            _examine(job, lines[-1].number)
        return []


def admit_parts(job: Admission, first: int, last: int) -> list[RequestView]:
    """Admit an interval of one source as one request for each part.

    Args:
        job: The source, policy and trigger, in the caller's transaction.
        first: First physical line.
        last: Last physical line, which has an indexed event.

    Returns:
        The requests in transcript order.

    Raises:
        ValueError: If admission refuses a part and does not pass over the
            cause. A read limit does not raise.
    """
    conn, source = job.conn, job.source
    if job.trigger != "explicit":
        first = _take_waiting(conn, source, first)
    requests: list[RequestView] = []
    safe = safe_limit(job.policy.max_input_bytes)
    lines = _lines(conn, source, first, last, safe)
    if lines and lines[0].start - lines[0].after > safe:
        # The lines before the first indexed one alone pass the limit.
        _skip(job, first, lines[0].number - 1, "evidence_byte_limit")
        first = lines[0].number
    for start, held in _split(lines, first, safe):
        requests += _pass_over(job, start, held)
    return requests
