"""Look for erased text after an erase, in each form that it can have.

The samples stay in memory only. The transcript format is JSON, so a leftover
can be escaped, and a page border of the store can cut the start off.
"""

from __future__ import annotations

import sqlite3
import zlib
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from muninn import store_text
from muninn.erase_archive import (
    Thread,
    copy_lines,
    other_lines,
    unowned_lines,
)
from muninn.scrub_spans import forms

SAMPLES, SAMPLE_BYTES, END_BYTES = 50, 48, 24
# A shorter start would match unrelated bytes and report false residue.
MIN_SAMPLE_BYTES = 12
# The end of a compressed line has its checksum, so it names one line.
PACKED = 5


class Removal(Protocol):
    """The rows that an erase removes from a store or from a bundle."""

    @property
    def events(self) -> Iterable[int]:
        """Ids of the events."""
        ...

    @property
    def lines(self) -> Iterable[tuple[int, int]]:
        """The (source id, line) pairs."""
        ...

    @property
    def sources(self) -> Iterable[int]:
        """Ids of the full sources."""
        ...


@dataclass(frozen=True)
class Check:
    """What to look for after the commit.

    Attributes:
        samples: The start of each text, with its other forms.
        keys: The identity of the full text of each start.
        threads: The erased event texts of each thread that stays.
        packed: The end of some compressed lines, by the line identity.
        match: True if the one sample is the text of ``--match``.
        origin: The origin that limits the match, or None.
    """

    samples: dict[bytes, list[bytes]]
    keys: dict[bytes, str]
    threads: dict[Thread, set[str]]
    packed: dict[str, bytes]
    match: bool = False
    origin: str | None = None


def _start(text: str) -> str:
    """Return the first characters that fit in a sample."""
    part = text[:SAMPLE_BYTES]
    while len(part.encode("utf-8", "surrogatepass")) > SAMPLE_BYTES:
        part = part[:-1]
    return part


def _end(text: str) -> str:
    """Return the last characters that fit in the sample of an end."""
    part = text[-END_BYTES:]
    while len(part.encode("utf-8", "surrogatepass")) > END_BYTES:
        part = part[1:]
    return part


def _add(samples: dict[bytes, list[bytes]], start: str, text: str) -> bytes:
    """Add one sample, and return its plain start."""
    plain = start.encode("utf-8", "surrogatepass")
    others = forms(start) + forms(_end(text))
    found = dict.fromkeys(f.encode("utf-8", "surrogatepass") for f in others)
    samples[plain] = [
        form
        for form in found
        if form != plain and len(form) >= MIN_SAMPLE_BYTES
    ]
    return plain


def plan_check(
    conn: sqlite3.Connection,
    texts: list[str],
    plan: Removal,
    match: str | None = None,
    origin: str | None = None,
) -> Check:
    """Take the samples before the delete.

    Args:
        conn: Read connection, used before the erase runs.
        texts: The texts about to be erased.
        plan: The rows about to be erased.
        match: The text of ``--match``. It is then the only sample.
        origin: The origin that limits the match.

    Returns:
        The check. It has up to 50 texts, longest text first.
    """
    samples: dict[bytes, list[bytes]] = {}
    keys: dict[bytes, str] = {}
    if match is not None:
        _add(samples, match, match)
    for text in sorted(texts, key=len, reverse=True) if match is None else ():
        start = _start(text)
        plain = start.encode("utf-8", "surrogatepass")
        if len(plain) >= MIN_SAMPLE_BYTES and plain not in samples:
            keys[_add(samples, start, text)] = store_text.text_key(text)
        if len(samples) == SAMPLES:
            break
    whole = set(plan.sources)
    threads: dict[Thread, set[str]] = {}
    for ident in plan.events:
        source, *thread, text = conn.execute(
            "SELECT s.id, s.provider, s.origin, s.thread_id, e.text"
            " FROM event e JOIN source s ON s.id = e.source_id"
            " WHERE e.id = ?",
            (ident,),
        ).fetchone()
        if source not in whole and len(text) >= MIN_SAMPLE_BYTES:
            key = (thread[0], thread[1], thread[2])
            threads.setdefault(key, set()).add(text)
    return Check(
        samples,
        keys,
        threads,
        _packed(conn, plan.lines, whole),
        match is not None,
        origin if match is not None else None,
    )


def _packed(
    conn: sqlite3.Connection,
    lines: Iterable[tuple[int, int]],
    sources: Iterable[int],
) -> dict[str, bytes]:
    """Return the end of a few compressed lines about to be erased."""
    found: dict[str, bytes] = {}
    sql = (
        "SELECT r.key, substr(r.body, ?) FROM source_line l"
        " JOIN raw_line r ON r.id = l.raw_id WHERE l.source_id = ?"
    )
    for source, line in lines:
        if len(found) >= PACKED:
            break
        found.update(
            conn.execute(
                f"{sql} AND l.line = ?", (-SAMPLE_BYTES, source, line)
            )
        )
    for source in sources:
        if len(found) >= PACKED:
            break
        found.update(
            conn.execute(f"{sql} LIMIT ?", (-SAMPLE_BYTES, source, PACKED))
        )
    return found


def _kept_bytes(
    conn: sqlite3.Connection, gone: set[int], origin: str | None
) -> Iterator[bytes]:
    """Yield each stored text, then each raw line that stays.

    With an origin, the texts and raw lines of only that origin are not
    kept.
    """
    used = "SELECT e.text_id FROM event_row e"
    values: tuple[str, ...] = ()
    if origin is not None:
        used += " JOIN source s ON s.id = e.source_id WHERE s.origin != ?"
        values = (origin,)
    for (value,) in conn.execute(
        "SELECT CAST(text AS BLOB) FROM event_text" f" WHERE id IN ({used})",
        values,
    ):
        yield value
    for table, column in (
        ("memory_candidate", "payload_json"),
        ("memory_decision", "locator_json"),
        ("knowledge", "retracted_reason"),
        ("knowledge_version", "content_json"),
        ("knowledge_version", "reason"),
        ("knowledge_version", "expiry_json"),
        ("knowledge_claim", "text"),
        ("review_evidence", "excerpt"),
        ("review_receipt", "no_change_reason"),
        ("unresolved", "item_json"),
    ):
        # CAST to BLOB, so that the bytes compare with the bytes of a sample.
        for (value,) in conn.execute(
            f"SELECT CAST({column} AS BLOB) FROM {table}"
            f" WHERE {column} IS NOT NULL"
        ):
            yield value
    others = None if origin is None else other_lines(conn, origin)
    for ident, body in store_text.raw_lines(conn):
        if ident not in gone and (others is None or ident in others):
            yield body


def _every(samples: dict[bytes, list[bytes]]) -> list[bytes]:
    """Return each form of the samples."""
    return [f for start, more in samples.items() for f in (start, *more)]


def _not_kept(
    left: dict[bytes, list[bytes]], kept: Iterator[bytes]
) -> dict[bytes, list[bytes]]:
    """Drop what a kept value holds, with one read of the kept values.

    Args:
        left: The other forms of each start.
        kept: The kept values.

    Returns:
        The starts that no value holds, each with the other forms that no
        value holds.
    """
    forms_left = _every(left)
    for value in kept:
        if not left:
            break
        if any(form in value for form in forms_left):
            left = {
                start: [form for form in more if form not in value]
                for start, more in left.items()
                if start not in value
            }
            forms_left = _every(left)
    return left


def _archived(
    conn: sqlite3.Connection, check: Check, copies: set[int], gone: set[int]
) -> int:
    """Count the raw lines that hold erased text and should not be there."""
    if not check.match:
        every = _every(check.samples)
        marks = "SELECT body FROM raw_line WHERE id = ?"
        return len(copies) + sum(
            any(form in body for form in every)
            for ident in gone - copies
            for (packed,) in conn.execute(marks, (ident,))
            for body in (zlib.decompress(packed),)
        )
    (text,) = check.samples
    whole = [
        form.encode("utf-8", "surrogatepass")
        for form in forms(text.decode("utf-8", "surrogatepass"))
    ]
    kept: set[int] = (
        set()
        if check.origin is None
        else other_lines(conn, check.origin) - gone
    )
    return len(
        copies
        | {
            ident
            for ident, body in store_text.raw_lines(conn)
            if ident not in kept and any(form in body for form in whole)
        }
    )


def leftovers(
    conn: sqlite3.Connection,
    home: Path,
    check: Check,
    scan: Callable[[Path, list[bytes]], list[str]],
) -> tuple[int, list[str], list[bytes]]:
    """Look for the samples in each file and in the archive.

    A text that a kept event, a kept raw line or a kept memory holds is not
    residue. For a match, the other forms are compared with the kept data only
    when a file holds one of them, because that reads the archive again.

    Args:
        conn: Connection after the commit.
        home: The folder to scan.
        check: The samples.
        scan: ``erase_residue.residue_scan``.

    Returns:
        How many samples no kept data holds, the files with a leftover, with
        ``raw_line:N`` for N archived lines, and the bytes of the last scan.
    """
    copies = copy_lines(conn, check.threads)
    gone = copies | unowned_lines(conn)
    ends = [
        end
        for key, end in check.packed.items()
        if not conn.execute(
            "SELECT 1 FROM raw_line WHERE key = ?", (key,)
        ).fetchone()
    ]
    left = {
        start: more
        for start, more in check.samples.items()
        if check.match
        or not conn.execute(
            "SELECT 1 FROM event_text t JOIN event_row e ON e.text_id = t.id"
            " WHERE t.key = ? LIMIT 1",
            (check.keys[start],),
        ).fetchone()
    }
    # An erased match is in no kept row, but its other forms can be.
    sure = check.match and check.origin is None
    if not sure:
        left = _not_kept(left, _kept_bytes(conn, gone, check.origin))
    wanted = _every(left) + ends
    found = scan(home, wanted)
    if found and sure and any(left.values()):
        (start,) = left
        others: dict[bytes, list[bytes]] = {f: [] for f in left[start]}
        kept = _not_kept(others, _kept_bytes(conn, gone, None))
        if len(kept) < len(others):
            wanted = [start, *kept, *ends]
            found = scan(home, wanted)
    archived = _archived(conn, check, copies, gone)
    if archived:
        found.append(f"raw_line:{archived}")
    return len(left), found, wanted
