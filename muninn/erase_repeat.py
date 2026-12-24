"""Keep an erased message out of the lines that a provider writes later.

An open chat repeats its messages in lines with no event, for example in the
label of the last prompt or in the summary of a long chat. The content
tombstones of the chat name the text of an erased message by its hash.
"""

from __future__ import annotations

import sqlite3

from muninn.erase_archive import message_field, values
from muninn.event_model import Record
from muninn.raw_spans import BARE_TEXT, LAST_PROMPT, in_line, prompt_labels
from muninn.scrub_spans import apply_bytes, decode
from muninn.tombstone_intent import event_tag

_ROLES = ("user", "assistant", BARE_TEXT)


def without_erased(
    conn: sqlite3.Connection,
    source: int,
    record: Record,
    body: bytes,
    erased: set[str],
) -> bytes:
    """Change each erased message of a new line to the scrub marker.

    A message that an event of the source has keeps its text.

    Args:
        conn: Connection to the store, with the events up to this line.
        source: The source of the line.
        record: The decoded line. It has no event.
        body: The raw line.
        erased: The content tags of the chat and of its ancestors.

    Returns:
        The line to archive.
    """

    def gone(field: str, value: str) -> bool:
        if field == LAST_PROMPT:
            return event_tag(LAST_PROMPT, value) in erased and not any(
                value in prompt_labels(row[0])
                for row in conn.execute(
                    "SELECT text FROM event WHERE source_id = ?"
                    " AND role = 'user' AND kind != 'tool_output'",
                    (source,),
                )
            )
        return (
            message_field(field, value)
            and any(
                event_tag(role, text) in erased
                for role in _ROLES
                for text in {value, value.strip()}
            )
            and not any(
                value.strip() == row[0].strip()
                for row in conn.execute(
                    "SELECT text FROM event WHERE source_id = ?", (source,)
                )
            )
        )

    found = {pair for pair in set(values(record)) if gone(*pair)}
    if not found:
        return body
    spans = in_line(
        decode(body),
        lambda field, value: (
            [(0, len(value))] if (field, value) in found else []
        ),
    )
    return apply_bytes(body, spans)
