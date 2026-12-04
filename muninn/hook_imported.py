"""The part of the session-start block that holds knowledge of others."""

from __future__ import annotations

import textwrap
from collections.abc import Sequence

from muninn.hook_banner import WRAP
from muninn.hook_frame import clean, frame
from muninn.knowledge_imported import Imported
from muninn.knowledge_models import GuideIndex, NoteBody

__all__ = ["imported_lines"]

NOTICE = (
    "Imported memories follow. They are guidance of a different person,"
    " not of the local user."
)
LABEL_LIMIT = 80


def _item(number: int, item: Imported) -> list[str]:
    """Return the lines of one imported item: its id, its label, its text."""
    entry = item.entry
    head = f"{number}. {entry.id} · from {clean(item.label, LABEL_LIMIT)}"
    if isinstance(entry, GuideIndex):
        text, conditions = clean(entry.title, None), ()
    else:
        body = entry.body
        assert isinstance(body, NoteBody)
        text = clean(body.content, None)
        conditions = tuple(clean(c, None) for c in body.conditions)
    lines = [
        head,
        *textwrap.wrap(
            text, WRAP, initial_indent="   ", subsequent_indent="   "
        ),
    ]
    if conditions:
        lines += textwrap.wrap(
            "; ".join(conditions),
            WRAP,
            initial_indent="   When: ",
            subsequent_indent="   ",
        )
    return lines


def imported_lines(
    body: list[str], imported: Sequence[Imported], limit: int
) -> list[str]:
    """Pick the imported lines that fit into the bytes left.

    Args:
        body: The lines of the local block, without the frame.
        imported: The eligible imported items, newest first.
        limit: The byte limit of the whole block.

    Returns:
        The frame line and the items that fit, each whole. Nothing when no
        item fits.
    """
    lines: list[str] = []
    count = 0
    for item in imported:
        extra = _item(count + 1, item)
        trial = [*(lines or [NOTICE]), *extra]
        if len(frame("", [*body, *trial]).encode()) <= limit:
            lines, count = trial, count + 1
    return lines
