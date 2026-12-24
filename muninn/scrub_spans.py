"""Find and apply the spans that ``muninn scrub`` replaces.

A span is a pair of character offsets in a raw line or in a saved file.
Scrub records keep spans, so a later read of the same line or file scrubs
the same text again.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3

SCRUBBED = "[scrubbed]"
LINE = "line"
FILE = "file"
# Offsets count characters of bytes decoded with this handler, which keeps
# every byte outside a span when the result is encoded again.
_ERRORS = "surrogateescape"

type Span = tuple[int, int]
type Spans = dict[tuple[str, str], list[Span]]


def forms(text: str) -> list[str]:
    """Return the forms of a text that a raw JSON line can hold.

    Args:
        text: The text to scrub.

    Returns:
        The plain form and each JSON-escaped form, longest first.
    """
    found = {
        text,
        json.dumps(text, ensure_ascii=False)[1:-1],
        json.dumps(text)[1:-1],
    }
    return sorted(found, key=lambda form: (-len(form), form))


def sha256_text(text: str) -> str:
    """Return the hex SHA-256 of a text, as a scrub record keeps it."""
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def find(haystack: str, needles: list[str]) -> list[Span]:
    """Return the merged spans of every needle in a text.

    Args:
        haystack: The text to search.
        needles: The forms of the text to scrub.

    Returns:
        Sorted spans that do not overlap.
    """
    spans: list[Span] = []
    for needle in needles:
        start = haystack.find(needle)
        while start >= 0:
            spans.append((start, start + len(needle)))
            start = haystack.find(needle, start + 1)
    return merge(spans)


def merge(spans: list[Span]) -> list[Span]:
    """Sort spans and join the ones that touch or overlap."""
    merged: list[Span] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def apply_text(text: str, spans: list[Span]) -> str:
    """Replace each span of a text with the scrub marker.

    Args:
        text: The original text.
        spans: Offsets in that text.

    Returns:
        The scrubbed text.
    """
    parts: list[str] = []
    last = 0
    for start, end in merge(spans):
        parts += [text[last:start], SCRUBBED]
        last = end
    parts.append(text[last:])
    return "".join(parts)


def apply_bytes(raw: bytes, spans: list[Span]) -> bytes:
    """Replace each span of a raw line with the scrub marker.

    Args:
        raw: The original line bytes.
        spans: Character offsets in the line decoded as UTF-8.

    Returns:
        The scrubbed line bytes.
    """
    text = raw.decode("utf-8", _ERRORS)
    return apply_text(text, spans).encode("utf-8", _ERRORS)


def decode(raw: bytes) -> str:
    """Decode a raw line the way span offsets count it."""
    return raw.decode("utf-8", _ERRORS)


def to_original(position: int, spans: list[Span]) -> int:
    """Map an offset in a scrubbed text to the offset in the original.

    Args:
        position: Offset in the scrubbed text.
        spans: The spans that made the scrubbed text from the original.

    Returns:
        The offset in the original text.
    """
    shift = 0
    for start, end in merge(spans):
        if start - shift + len(SCRUBBED) > position:
            break
        shift += (end - start) - len(SCRUBBED)
    return position + shift


def originals(new: list[Span], spans: list[Span]) -> list[Span]:
    """Map the spans of a scrubbed text to the original text.

    Args:
        new: Spans in the scrubbed text.
        spans: The spans that made the scrubbed text from the original.

    Returns:
        The new spans, in the coordinates of the original.
    """
    return [(to_original(a, spans), to_original(b, spans)) for a, b in new]


def load(conn: sqlite3.Connection) -> Spans:
    """Read the spans of each scrubbed line and file.

    Args:
        conn: Any connection to the store.

    Returns:
        Spans by (kind, subject hash).
    """
    found: Spans = {}
    rows = conn.execute(
        "SELECT kind, subject, span_start, span_end FROM scrub_record"
        " WHERE kind IN ('line', 'file')"
    )
    for kind, subject, start, end in rows:
        found.setdefault((kind, subject), []).append((start, end))
    return found


def scrub_text(conn: sqlite3.Connection, subject: str, text: str) -> str:
    """Apply the scrub records of a line to a text read from that line.

    A record keeps the SHA-256 of the scrubbed text and the length of its
    span, so a window of the text with that hash and length is the match.

    Args:
        conn: Any connection to the store.
        subject: The hash of the original line.
        text: A field text of the original line.

    Returns:
        The text with each matching window changed to the scrub marker.
    """
    wanted: dict[str, set[int]] = {}
    for digest, start, end in conn.execute(
        "SELECT text_sha256, span_start, span_end FROM scrub_record"
        " WHERE kind = 'line' AND subject = ?",
        (subject,),
    ):
        wanted.setdefault(digest, set()).add(end - start)
    spans: list[Span] = []
    for digest, lengths in wanted.items():
        for length in lengths:
            spans += [
                (start, start + length)
                for start in range(len(text) - length + 1)
                if sha256_text(text[start : start + length]) == digest
            ]
    return apply_text(text, spans) if spans else text
