"""Find the start of a scrubbed text in the cut prompts of Claude Code.

Claude Code writes the first characters of a prompt again in the field
``lastPrompt``. A search for the full text does not find them.
"""

from __future__ import annotations

import json
import sqlite3

from muninn.raw_spans import (
    LAST_PROMPT,
    cut_prompt,
    flat,
    in_line,
    prompt_labels,
    uncut,
)
from muninn.scrub_spans import Span

type Texts = list[tuple[int, str]]  # event text ids and texts


class CutPrompts:
    """The messages that hold the text to scrub, for each source."""

    def __init__(
        self, conn: sqlite3.Connection, text: str, found: Texts
    ) -> None:
        """Read the sources of the messages.

        Args:
            conn: Any connection to the store.
            text: The text to scrub.
            found: The event texts that hold it, before their change.
        """
        self._conn = conn
        self._text = flat(text)
        self._labels = prompt_labels(text)
        self._held = {ident for ident, _ in found}
        self._prompts: dict[int, list[str]] = {}
        for ident, message in found:
            whole = flat(message)
            for (source,) in conn.execute(
                "SELECT DISTINCT source_id FROM event_row WHERE text_id = ?",
                (ident,),
            ):
                self._prompts.setdefault(source, []).append(whole)

    def spans(self, raw_id: int, line: str) -> list[Span]:
        """Find the cut text in one raw line.

        Args:
            raw_id: The id of the raw line.
            line: The decoded raw line.

        Returns:
            Spans in the line.
        """
        if f'"{LAST_PROMPT}"' not in line:
            return []
        try:
            json.loads(line)
        except ValueError:
            return []
        sources = [
            row[0]
            for row in self._conn.execute(
                "SELECT DISTINCT source_id FROM source_line WHERE raw_id = ?",
                (raw_id,),
            )
        ]
        prompts = [p for s in sources for p in self._prompts.get(s, ())]

        def match(field: str, value: str) -> list[Span]:
            if field != LAST_PROMPT:
                return []
            spans = cut_prompt(value, self._text, prompts)
            if not spans and value in self._labels:
                spans = [(0, len(value))]
            return [] if spans and self._other(sources, value) else spans

        return in_line(line, match)

    def _other(self, sources: list[int], value: str) -> bool:
        """Tell whether a message without the text has the same start.

        That message keeps these characters, and the line can be its copy.

        Returns:
            True if the line must stay as it is.
        """
        part = flat(uncut(value))
        return any(
            ident not in self._held and flat(text).startswith(part)
            for source in sources
            for ident, text in self._conn.execute(
                "SELECT t.id, t.text FROM event_row e JOIN event_text t"
                " ON t.id = e.text_id WHERE e.source_id = ?",
                (source,),
            )
        )
