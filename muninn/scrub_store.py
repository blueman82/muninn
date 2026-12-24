"""Scrub event texts, archived lines and saved files of the store.

Each function counts the matches. With ``apply`` set it also changes the
store inside the caller's transaction. Scrub records keep spans, hashes and
offsets, never the scrubbed text.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import cast

from muninn import classify, ingest_saved, scrub_spans, store_text
from muninn.scrub_prompt import CutPrompts, Texts

type Forms = list[str]
type Place = tuple[str, str, str, str, Path]  # provider, root, path, session


def replace_forms(text: str, forms: Forms) -> str:
    """Replace each form of the scrubbed text, longest form first."""
    for form in forms:
        text = text.replace(form, scrub_spans.SCRUBBED)
    return text


def _holds(text: str, forms: Forms) -> bool:
    """Tell whether a text holds any form."""
    return any(form in text for form in forms)


def event_texts(conn: sqlite3.Connection, forms: Forms) -> Texts:
    """Return the id and the text of each event text that holds a form."""
    return [
        (ident, text)
        for ident, text in conn.execute("SELECT id, text FROM event_text")
        if _holds(text, forms)
    ]


def events(
    conn: sqlite3.Connection, forms: Forms, found: Texts, apply: bool
) -> tuple[int, set[int]]:
    """Count and change the events of the texts that hold a form.

    Args:
        conn: Writer connection inside the caller's transaction.
        forms: The forms of the text to scrub.
        found: The texts from ``event_texts``.
        apply: True changes the store.

    Returns:
        The number of events and the source ids.
    """
    count = 0
    sources: set[int] = set()
    names = ", ".join(store_text.EVENT_COLUMNS)
    for text_id, text in found:
        rows = conn.execute(
            f"SELECT id, {names} FROM event WHERE text_id = ?", (text_id,)
        ).fetchall()
        count += len(rows)
        sources.update(row[1] for row in rows)
        if not apply:
            continue
        new = replace_forms(text, forms)
        for row in rows:
            event: dict[str, object] = dict(
                zip(store_text.EVENT_COLUMNS, row[1:], strict=True)
            )
            conn.execute("DELETE FROM event WHERE id = ?", (row[0],))
            store_text.add_event(conn, event, new, row[0])
    return count, sources


def _original_spans(
    conn: sqlite3.Connection,
    key: str,
    body: bytes,
    new: list[scrub_spans.Span],
) -> dict[str, list[scrub_spans.Span]]:
    """Return the new spans of a line, for each version of the line.

    Args:
        conn: Any connection to the store.
        key: The key of the archived body.
        body: The archived body.
        new: The new spans, in the coordinates of the archived body.

    Returns:
        New spans by the subject of the archived body and of each earlier
        version, in the coordinates of that version.
    """
    earlier: dict[str, list[scrub_spans.Span]] = {}
    for subject, start, end in conn.execute(
        "SELECT subject, span_start, span_end FROM scrub_record"
        " WHERE kind = 'line' AND digest = ?",
        (key,),
    ):
        earlier.setdefault(subject, []).append((start, end))
    # A merged store can hold the archived body, and it finds only its hash.
    return {classify.record_hash(body): new} | {
        subject: scrub_spans.originals(new, spans)
        for subject, spans in earlier.items()
    }


def _record(
    conn: sqlite3.Connection,
    kind: str,
    subject: str,
    span: scrub_spans.Span,
    text: str,
    digest: str | None = None,
) -> None:
    """Insert one scrub record unless the same span is there."""
    if conn.execute(
        "SELECT 1 FROM scrub_record WHERE kind = ? AND subject = ?"
        " AND span_start = ? AND span_end = ? AND origin = 'local'",
        (kind, subject, *span),
    ).fetchone():
        return
    conn.execute(
        "INSERT INTO scrub_record(kind, subject, span_start, span_end,"
        " digest, text_sha256, created_at) VALUES (?,?,?,?,?,?,?)",
        (
            kind,
            subject,
            *span,
            digest,
            scrub_spans.sha256_text(text),
            time.time(),
        ),
    )


def _store_line(
    conn: sqlite3.Connection, ident: int, body: bytes, new: bytes
) -> str:
    """Give an archived line its scrubbed body and return the new key."""
    key = store_text.line_key(new)
    same = conn.execute(
        "SELECT id FROM raw_line WHERE key = ?", (key,)
    ).fetchone()
    if same is None:
        conn.execute(
            "UPDATE raw_line SET key = ?, body = ? WHERE id = ?",
            (key, zlib.compress(new), ident),
        )
        return key
    conn.execute(
        "UPDATE source_line SET raw_id = ? WHERE raw_id = ?",
        (same[0], ident),
    )
    conn.execute("DELETE FROM raw_line WHERE id = ?", (ident,))
    return key


def _record_line(
    conn: sqlite3.Connection,
    body: bytes,
    spans: list[scrub_spans.Span],
    new_key: str,
    text: str | None = None,
) -> None:
    """Record the spans of an archived line that gets a new body.

    Args:
        conn: Writer connection inside the caller's transaction.
        body: The archived body before the change.
        spans: The new spans in that body.
        new_key: The key of the body after the change.
        text: The text to scrub, or None for the text of each span.
    """
    decoded = scrub_spans.decode(body)
    key = store_text.line_key(body)
    for subject, originals in _original_spans(conn, key, body, spans).items():
        for (start, end), original in zip(spans, originals, strict=True):
            part = decoded[start:end] if text is None else text
            _record(conn, scrub_spans.LINE, subject, original, part, new_key)
        conn.execute(
            "UPDATE scrub_record SET digest = ? WHERE kind = 'line'"
            " AND subject = ?",
            (new_key, subject),
        )


def scrub_read(
    conn: sqlite3.Connection,
    subject: str,
    raw: bytes,
    spans: list[scrub_spans.Span],
) -> bytes:
    """Change a transcript line before its archive, and record the spans.

    The records let a later scrub or erase of the archived line find the
    transcript line that it came from.

    Args:
        conn: Writer connection inside the caller's transaction.
        subject: The hash and the number of the transcript line.
        raw: The transcript line.
        spans: All spans to change, as offsets in that line.

    Returns:
        The line to archive.
    """
    body = raw.rstrip(b"\r\n")
    decoded = scrub_spans.decode(body)
    new = scrub_spans.apply_bytes(body, spans)
    key = store_text.line_key(new)
    for start, end in scrub_spans.merge(spans):
        span, part = (start, end), decoded[start:end]
        _record(conn, scrub_spans.LINE, subject, span, part, key)
    conn.execute(
        "UPDATE scrub_record SET digest = ? WHERE kind = 'line'"
        " AND subject = ?",
        (key, subject),
    )
    return new


def scrub_line(
    conn: sqlite3.Connection,
    source_id: int,
    line: int,
    spans: list[scrub_spans.Span],
    *,
    record: bool,
) -> None:
    """Change spans of one archived line of one source.

    A different source with the same raw line keeps its line.

    Args:
        conn: Writer connection inside the caller's transaction.
        source_id: The source of the line.
        line: The 1-based line number.
        spans: Character offsets in the archived line.
        record: True makes the scrub records, for a later read of the line.
    """
    body = store_text.archived(conn, source_id, line)
    if body is None:
        return
    new = scrub_spans.apply_bytes(body, spans)
    # REPLACE starts no delete trigger, and the old raw line would stay.
    conn.execute(
        "DELETE FROM source_line WHERE source_id = ? AND line = ?",
        (source_id, line),
    )
    store_text.add_line(conn, source_id, line, new)
    if record:
        _record_line(conn, body, spans, store_text.line_key(new))


def raw_lines(
    conn: sqlite3.Connection,
    forms: Forms,
    text: str,
    found_texts: Texts,
    apply: bool,
) -> tuple[int, set[int]]:
    """Count and change the archived lines that hold a form.

    A cut prompt of Claude Code can hold only the start of the text.

    Args:
        conn: Writer connection inside the caller's transaction.
        forms: The forms of the text to scrub.
        text: The text to scrub, for the hash in each scrub record.
        found_texts: The event texts that hold a form, before their change.
        apply: True changes the store.

    Returns:
        The number of lines and the ids of their raw line rows.
    """
    rows = conn.execute("SELECT id, body FROM raw_line").fetchall()
    found: set[int] = set()
    prompts = CutPrompts(conn, text, found_texts)
    for ident, packed in rows:
        body = zlib.decompress(packed)
        decoded = scrub_spans.decode(body)
        spans = scrub_spans.merge(
            scrub_spans.find(decoded, forms) + prompts.spans(ident, decoded)
        )
        if not spans:
            continue
        found.add(ident)
        if not apply:
            continue
        new_key = _store_line(
            conn, ident, body, scrub_spans.apply_bytes(body, spans)
        )
        _record_line(conn, body, spans, new_key, text)
    return len(found), found


def places(
    conn: sqlite3.Connection,
    sources: set[int],
    raw_ids: set[int],
    roots: dict[str, Path],
) -> list[Place]:
    """Return the transcript of each source that holds the text.

    Args:
        conn: Any connection to the store.
        sources: Sources with an event that holds the text.
        raw_ids: Archived lines that hold the text.
        roots: The provider roots.

    Returns:
        A provider, root, path, session id and file for each source.
    """
    ids = set(sources)
    for raw_id in raw_ids:
        ids.update(
            row[0]
            for row in conn.execute(
                "SELECT source_id FROM source_line WHERE raw_id = ?",
                (raw_id,),
            )
        )
    found: list[Place] = []
    for ident in sorted(ids):
        row = conn.execute(
            "SELECT provider, root, path, session_root FROM source"
            " WHERE id = ?",
            (ident,),
        ).fetchone()
        if row is None:
            continue
        provider, root, path, session = row
        if root == "cursor-imports":
            file = Path(path.rsplit("#", 1)[0])
        elif root in roots:
            file = roots[root] / path
        else:
            continue
        found.append((provider, root, path, session, file))
    return found


def _previews(value: object) -> Iterator[str]:
    """Yield each preview text of a decoded transcript record."""
    if isinstance(value, str):
        if value.lstrip().startswith(ingest_saved.PREVIEW):
            yield value
    elif isinstance(value, list):
        for part in cast(list[object], value):
            yield from _previews(part)
    elif isinstance(value, dict):
        for part in cast(dict[str, object], value).values():
            yield from _previews(part)


def saved_files(
    conn: sqlite3.Connection, found: list[Place]
) -> dict[Path, tuple[str, bytes]]:
    """Read each saved tool output file that a transcript line names.

    Args:
        conn: Any connection to the store.
        found: The transcripts to look at.

    Returns:
        The text and the bytes of each readable saved file.
    """
    files: dict[Path, tuple[str, bytes]] = {}
    for provider, _, path, session, transcript in found:
        if provider != "claude":
            continue
        rows = conn.execute(
            "SELECT r.body FROM source s"
            " JOIN source_line l ON l.source_id = s.id"
            " JOIN raw_line r ON r.id = l.raw_id"
            " WHERE s.provider = ? AND s.path = ?",
            (provider, path),
        )
        for (packed,) in rows:
            try:
                record = json.loads(zlib.decompress(packed))
            except ValueError:
                continue
            for text in _previews(record):
                saved = ingest_saved.saved_path(
                    provider, transcript, session, text, _call_id(record)
                )
                data = saved and ingest_saved.read_file(saved, transcript)
                if saved is not None and data:
                    files[saved] = data
    return files


def _call_id(record: object) -> str | None:
    """Return the id of the call that a tool result answers."""
    for part in _blocks(record):
        if part.get("type") == "tool_result":
            return str(part.get("tool_use_id"))
    return None


def _blocks(record: object) -> list[dict[str, object]]:
    """Return the content blocks of a Claude transcript record."""
    if not isinstance(record, dict):
        return []
    message = cast(dict[str, object], record).get("message")
    content = (
        cast(dict[str, object], message).get("content")
        if isinstance(message, dict)
        else None
    )
    if not isinstance(content, list):
        return []
    return [
        cast(dict[str, object], block)
        for block in cast(list[object], content)
        if isinstance(block, dict)
    ]


def files(
    conn: sqlite3.Connection,
    saved: dict[Path, tuple[str, bytes]],
    forms: Forms,
    text: str,
    apply: bool,
) -> list[str]:
    """Find the saved files that hold a form and record their spans.

    Args:
        conn: Writer connection inside the caller's transaction.
        saved: The saved files, with text and bytes.
        forms: The forms of the text to scrub.
        text: The text to scrub, for the hash in each scrub record.
        apply: True makes the scrub records.

    Returns:
        The paths of the files that hold the text.
    """
    held: list[str] = []
    for path, (decoded, data) in saved.items():
        spans = scrub_spans.find(decoded, forms)
        if not spans:
            continue
        held.append(str(path))
        if apply:
            subject = hashlib.sha256(data).hexdigest()
            for span in spans:
                _record(conn, scrub_spans.FILE, subject, span, text)
    return sorted(held)
