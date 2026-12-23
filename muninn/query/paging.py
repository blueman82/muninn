"""Split rendered hits into pages that fit the output size budget."""

from __future__ import annotations

import json
from typing import Any

from muninn.query.answers import Answer, error
from muninn.query.index_age import MAX_INDEX_AGE

OUTPUT_LIMIT = 6144  # bytes of json.dumps
# Bytes of json.dumps(tool_output_hits) on a page while event hits remain.
# In 114 recorded searches this left room for an event hit on each page 1.
TOOL_OUTPUT_BUDGET = 1100
SNIPPET_FLOOR = 40  # shortest snippet that the tool output budget makes


def output_size(out: Answer) -> int:
    """Return the bytes the answer will occupy on the wire.

    Args:
        out: A search answer.

    Returns:
        The size of the JSON line the CLI will print, including the fields
        it adds.
    """
    # Reserve the largest freshness fields so a heartbeat tick cannot move
    # a hit across a page boundary. The CLI adds `logged` and a newline.
    wire = out | {
        "index_age_s": MAX_INDEX_AGE,
        "poller": "stale",
        "logged": False,
    }
    return len(json.dumps(wire).encode("utf-8")) + 1


def _too_big(current: Answer) -> bool:
    """Say whether the page being built is over the size budget."""
    return output_size(current) > OUTPUT_LIMIT


def _new_page(
    out: Answer, hits: list[Answer], number: int, offsets: tuple[int, int]
) -> Answer:
    """Return a page with no event hits. Knowledge rides on page one.

    Args:
        out: The answer with every hit, knowledge and tool output hit.
        hits: Every rendered event hit.
        number: The number of the page.
        offsets: The index of the next event hit and of the next tool
            output hit to place.

    Returns:
        The page, with each tool output hit not on an earlier page.
    """
    offset, tool_offset = offsets
    tools = out["tool_output_hits"]
    return out | {
        "page": number,
        "hits": [],
        "knowledge": (
            [dict(k) for k in out["knowledge"]] if number == 1 else []
        ),
        "tool_output_hits": [dict(h) for h in tools[tool_offset:]],
        "tool_output_has_more": False,
        "has_more": offset < len(hits),
        "stages": out["stages"] | {"returned": 0},
    }


def _tool_bytes(tools: list[Answer]) -> int:
    """Return the bytes of the JSON of a list of tool output hits."""
    return len(json.dumps(tools).encode("utf-8"))


def _budget_tools(current: Answer) -> None:
    """Fit the tool output hits of a page into TOOL_OUTPUT_BUDGET.

    The longest snippet gets shorter first, down to SNIPPET_FLOOR. Then the
    last hits leave the page for the next page, but one hit stays.

    Args:
        current: The page, edited in place.
    """
    tools: list[Answer] = current["tool_output_hits"]
    while _tool_bytes(tools) > TOOL_OUTPUT_BUDGET and (
        left := [h for h in tools if len(h["snippet"]) > SNIPPET_FLOOR]
    ):
        hit = max(left, key=lambda h: len(h["snippet"]))
        hit["snippet"] = hit["snippet"][
            : max(SNIPPET_FLOOR, len(hit["snippet"]) // 2)
        ]
        hit["snippet_truncated"] = True
    while _tool_bytes(tools) > TOOL_OUTPUT_BUDGET and len(tools) > 1:
        tools.pop()
        current["tool_output_has_more"] = True
        current["has_more"] = True


def _shrink(current: Answer, key: str, field: str) -> None:
    """Halve the longest text of a list until the page fits or none remains.

    Knowledge IDs, revisions and evidence identities, and the refs of tool
    output hits, stay on the page. Only the text previews get shorter.
    """
    while _too_big(current) and (
        left := [item for item in current[key] if item[field]]
    ):
        entry = max(left, key=lambda item: len(item[field]))
        entry[field] = entry[field][: len(entry[field]) // 2]
        entry[f"{field}_truncated"] = True


def _truncate_snippet(current: Answer, hit: dict[str, Any]) -> Answer | None:
    """Cut a lone hit's snippet to the longest prefix that still fits.

    Args:
        current: The page, already holding ``hit`` as its only entry.
        hit: The oversized hit, edited in place.

    Returns:
        A refusal when the hit's metadata alone is too big, else None.
    """
    snippet = hit["snippet"]
    hit["snippet_truncated"] = True
    hit["snippet"] = ""
    if _too_big(current):
        return error("output_too_large") | {
            "note": f"Hit {hit['id']} metadata exceeds 6 KiB; "
            f"use muninn open {hit['id']} to inspect the original.",
        }
    # Binary search: the size grows with the prefix length.
    low, high = 0, len(snippet)
    while low < high:
        middle = (low + high + 1) // 2
        hit["snippet"] = snippet[:middle]
        if _too_big(current):
            high = middle - 1
        else:
            low = middle
    hit["snippet"] = snippet[:low]
    return None


def _fill(
    current: Answer, hits: list[Answer], offset: int, limit: int
) -> tuple[int, Answer | None]:
    """Add hits to a page until it is full by count or by size.

    Args:
        current: The page, edited in place.
        hits: Every rendered hit.
        offset: Index of the next hit to place.
        limit: Most hits on a page.

    Returns:
        The index of the next unplaced hit, and a refusal if one hit alone
        cannot fit.
    """
    while offset < len(hits) and len(current["hits"]) < limit:
        hit = dict(hits[offset])
        current["hits"].append(hit)
        current["stages"]["returned"] = len(current["hits"])
        current["has_more"] = (
            offset + 1 < len(hits) or current["tool_output_has_more"]
        )
        if _too_big(current):
            if (
                len(current["hits"]) > 1
                or current["knowledge"]
                or current["tool_output_hits"]
            ):
                current["hits"].pop()
                current["stages"]["returned"] = len(current["hits"])
                current["has_more"] = True
                break
            failure = _truncate_snippet(current, hit)
            if failure is not None:
                return offset, failure
        offset += 1
    return offset, None


def paginate(hits: list[Answer], out: Answer, limit: int, page: int) -> Answer:
    """Partition rendered hits into pages and return the requested one.

    Pages are built in order because where page N starts depends on how
    many hits earlier pages could hold within OUTPUT_LIMIT.

    Args:
        hits: Every rendered hit in display order.
        out: The answer so far (knowledge, stages and metadata).
        limit: Most hits on a page.
        page: The 1-based page wanted; a page past the end comes back
            empty with ``has_more`` false.

    Returns:
        The page, or an ``output_too_large`` refusal when metadata alone
        exceeds the budget.
    """
    offset, tool_offset, number = 0, 0, 1
    tools = len(out["tool_output_hits"])
    while True:
        current = _new_page(out, hits, number, (offset, tool_offset))
        if offset < len(hits):
            _budget_tools(current)
        _shrink(current, "knowledge", "text")
        _shrink(current, "tool_output_hits", "snippet")
        if _too_big(current):
            if current["knowledge"] and page > 1:
                # Knowledge fills a whole page; event hits start on the next.
                number += 1
                continue
            return error("output_too_large") | {
                "note": "Search metadata exceeds 6 KiB; narrow query/scope. "
                "For oversized knowledge, use muninn know list/show; "
                "search --page 2 continues to event hits.",
                "has_more": bool(current["knowledge"] and hits),
            }
        offset, failure = _fill(current, hits, offset, limit)
        if failure is not None:
            return failure
        if number == page:
            return current
        tool_offset += len(current["tool_output_hits"])
        done = offset == len(hits) and tool_offset == tools
        number = page if done else number + 1
