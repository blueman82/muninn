"""Plain text for ``muninn search`` when a person reads it at a terminal.

The owner asked for readable search output with no new flag. An AI session,
a pipe and ``--pretty`` still get the JSON answer, so no script sees a change.
The text shows only fields that the JSON answer already holds.
"""

from __future__ import annotations

import shlex
import textwrap
from collections.abc import Mapping, Sequence
from typing import Any

from muninn.hook_status import printable

__all__ = ["search_text"]

WIDTH = 79
INDENT = "   "
EMPTY = "No hits and no knowledge entries match this search."


def _field(item: Mapping[str, Any], key: str, missing: str = "-") -> str:
    """Give one field as printable text, or ``missing`` when it is absent."""
    value = item.get(key)
    return printable(str(value)) if value not in (None, "") else missing


def _wrapped(text: str, indent: str = INDENT) -> list[str]:
    """Wrap text to the line limit. A long word such as a ref stays whole."""
    return textwrap.wrap(
        text,
        WIDTH,
        initial_indent=indent,
        subsequent_indent=indent,
        break_long_words=False,
        break_on_hyphens=False,
    )


def _origin_line(item: Mapping[str, Any]) -> list[str]:
    """Name the label of an imported item. A local item gets no line."""
    origin = item.get("origin")
    if origin in (None, "", "local"):
        return []
    label = _field(item, "origin_label", _field(item, "origin"))
    return _wrapped(f"origin: {label}")


def _hit_lines(number: int, hit: Mapping[str, Any]) -> list[str]:
    """Give the head line, the ref and the snippet of one hit."""
    date = _field(hit, "ts")[:10]
    head = f"{number}. {date} {_field(hit, 'provider')} {_field(hit, 'kind')}"
    return [
        *_wrapped(head, ""),
        *_wrapped(f"ref: {_field(hit, 'ref')}"),
        *_origin_line(hit),
        *_wrapped(_field(hit, "snippet", "")),
    ]


def _next_page(argv: Sequence[str], page: int) -> list[str]:
    """Give the search command line of the next page."""
    kept: list[str] = []
    skip = False
    for word in argv:
        if skip:
            skip = False
        elif word == "--page":
            skip = True
        elif not word.startswith("--page="):
            kept.append(word)
    command = shlex.join(["muninn", *kept, "--page", str(page + 1)])
    return ["More hits. Next page:", *_wrapped(command)]


def search_text(out: Mapping[str, Any], argv: Sequence[str]) -> str:
    """Render one search answer as plain text for a person.

    Args:
        out: The search answer.
        argv: The command line after ``muninn``, without ``--pretty``.

    Returns:
        The text to print, with no trailing newline.
    """
    hits: Sequence[Mapping[str, Any]] = out.get("hits") or []
    knowledge: Sequence[Mapping[str, Any]] = out.get("knowledge") or []
    shown: Sequence[Mapping[str, Any]] = out.get("tool_output_hits") or []
    if not hits and not knowledge and not shown:
        return EMPTY
    lines: list[str] = []
    for number, hit in enumerate(hits, 1):
        lines += [*_hit_lines(number, hit), ""]
    if shown:
        lines += ["Tool output hits:", ""]
        for number, hit in enumerate(shown, 1):
            lines += [*_hit_lines(number, hit), ""]
    for entry in knowledge:
        lines += [
            *_wrapped(f"knowledge {_field(entry, 'id')}", ""),
            *_origin_line(entry),
            *_wrapped(_field(entry, "text", "")),
            "",
        ]
    noun = "hit" if len(hits) == 1 else "hits"
    lines.append(f"{len(hits)} {noun} on this page.")
    if out.get("tool_output_has_more"):
        later = out["page"] + 1
        lines += _wrapped(
            f"More tool output hits are on page {later}. Use --page {later},"
            " or --kind tool_output for tool output only.",
            "",
        )
    if out.get("has_more"):
        lines += _next_page(argv, out["page"])
    return "\n".join(lines)
