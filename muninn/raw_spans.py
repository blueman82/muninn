"""Find the places in a raw JSON line that hold a message text.

A span is a pair of character offsets. The offsets of a JSON string differ
from those of its value, because a character can be escaped.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Iterator

from muninn.scrub_spans import Span, find, merge

# A shorter text can be a part of unrelated words.
MIN_PART = 48
# Claude Code writes the start of a prompt again in this field, with one
# space for each run of white space and this mark where it cuts the text.
LAST_PROMPT = "lastPrompt"
# No event has this role. Its content tag names a text without outer space.
BARE_TEXT = "bareText"
CUT_MARK = "\u2026"
LABEL_UNITS = 200
_PASTE = re.compile(
    r"\n{0,2}<pasted_content[^>\n]*>\n?|\n?</pasted_content[^>\n]*>"
)
# The first UTF-16 unit of a character that has two.
_HALF = re.compile(r"[\ud800-\udbff]$")
_COMMAND = re.compile(r"<command-(name|args)>(.*?)</command-\1>", re.DOTALL)
_TOKEN = re.compile(r'"[^"\\]*+(?:\\.[^"\\]*+)*+"|[][{}:,]', re.DOTALL)
_CHARACTER = re.compile(
    r"\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}"
    r"|\\u[0-9a-fA-F]{4}|\\.|.",
    re.DOTALL,
)


def flat(text: str) -> str:
    """Return a text with one space for each run of white space."""
    return " ".join(text.split())


def uncut(label: str) -> str:
    """Return a cut prompt without its mark and without half an emoji."""
    part = label.removesuffix(CUT_MARK)
    return part if part == label else _HALF.sub("", part)


def prompt_label(text: str) -> str:
    """Return the ``lastPrompt`` that Claude Code writes for a prompt.

    It counts 200 UTF-16 units, as JavaScript does.
    """
    line = text.replace("\n", " ").strip()
    # One character more than the limit is sufficient to see a longer text.
    units = line[: LABEL_UNITS + 1].encode("utf-16-le", "surrogatepass")
    if len(units) <= 2 * LABEL_UNITS:
        return line
    cut = units[: 2 * LABEL_UNITS].decode("utf-16-le", "surrogatepass")
    return cut.strip() + CUT_MARK


def prompt_labels(text: str) -> set[str]:
    """Return each ``lastPrompt`` that can belong to a prompt.

    Claude Code can leave out the tags of pasted text. For a command it
    writes only the name and the arguments.
    """
    labels = {prompt_label(text)}
    if "pasted_content" in text:
        labels.add(prompt_label(_PASTE.sub("", text)))
    parts = dict(_COMMAND.findall(text)) if "<command-name>" in text else {}
    if "name" in parts:
        labels.add(prompt_label(f"{parts['name']} {parts.get('args', '')}"))
    return labels


def strings(line: str) -> Iterator[tuple[str, Span]]:
    """Yield the field name and the span of each JSON string value.

    Args:
        line: One line of valid JSON.

    Yields:
        The nearest field name, and the offsets between the quotes.
    """
    outer: list[str] = []
    field = ""
    held: Span | None = None
    for token in _TOKEN.finditer(line):
        mark = token[0]
        if mark[0] == '"':
            held = token.span()
            continue
        if held is not None:
            if mark == ":":
                field = json.loads(line[slice(*held)])
            else:
                yield field, (held[0] + 1, held[1] - 1)
            held = None
        if mark in "[{":
            outer.append(field)
        elif mark in "]}":
            field = outer.pop()
        elif mark == ",":
            field = outer[-1]
    if held is not None:
        yield field, (held[0] + 1, held[1] - 1)


def in_line(line: str, match: Callable[[str, str], list[Span]]) -> list[Span]:
    """Find the spans of a raw line that a rule selects.

    Args:
        line: One line of valid JSON.
        match: Gives the spans in a value, from its field name and the value.

    Returns:
        Sorted spans in the line.
    """
    found: list[Span] = []
    for field, (begin, end) in strings(line):
        inner = line[begin:end]
        value: str = json.loads(f'"{inner}"', strict=False)
        spans = match(field, value)
        if spans:
            at = [m.start() for m in _CHARACTER.finditer(inner)]
            at.append(len(inner))
            found += [(begin + at[a], begin + at[b]) for a, b in spans]
    return merge(found)


def quotes(value: str, texts: Iterable[str]) -> list[Span]:
    """Find each text in a value, with any white space between its words.

    Args:
        value: The value to search.
        texts: Texts from ``flat``.

    Returns:
        Sorted spans in the value.
    """
    whole = flat(value)
    return merge(
        [
            match.span()
            for text in texts
            if text in whole
            for match in re.finditer(
                r"\s+".join(map(re.escape, text.split())), value
            )
        ]
    )


def _positions(value: str) -> list[int]:
    """Return the offset in a value of each character of ``flat(value)``."""
    found: list[int] = []
    for word in re.finditer(r"\S+", value):
        if found:
            found.append(word.start() - 1)
        found += range(*word.span())
    return found


def cut_prompt(value: str, text: str, prompts: list[str]) -> list[Span]:
    """Find the part of a text that a cut prompt holds.

    Args:
        value: The value of a ``lastPrompt`` field.
        text: The text to find, from ``flat``.
        prompts: The messages of that chat that hold the text, from ``flat``.

    Returns:
        Spans in the value. The full value counts if it is a long start of
        the text, also when no message holds the text.
    """
    cut = uncut(value)
    part, at = flat(cut), _positions(cut)
    for prompt in prompts:
        spans = [
            (at[start], at[end - 1] + 1 if end < len(part) else len(value))
            for start, end in find(prompt, [text])
            if start < len(part) and prompt.startswith(part)
        ]
        if spans:
            return spans
    if len(part) >= MIN_PART and text.startswith(part):
        return [(0, len(value))]
    return []
