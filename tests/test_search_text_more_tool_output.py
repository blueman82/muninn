"""The plain search text tells when a page cut tool output hits."""

from __future__ import annotations

import unittest

from muninn.cli_search_text import search_text

ARGV = ["search", "word"]
HINT = "--kind tool_output"


def hit(ref: str, kind: str) -> dict[str, object]:
    """Return one search hit.

    Args:
        ref: The ref of the hit.
        kind: The kind of the hit.

    Returns:
        The hit as the JSON answer holds it.
    """
    return {
        "ts": "2026-12-01T10:00:00Z",
        "provider": "codex",
        "kind": kind,
        "ref": ref,
        "snippet": "a «word» here",
    }


def answer(more: bool, page: int = 1) -> dict[str, object]:
    """Return an answer with one event hit and one tool hit.

    Args:
        more: The value of ``tool_output_has_more`` and ``has_more``.
        page: The number of the page.

    Returns:
        The search answer.
    """
    return {
        "hits": [hit("codex:t1:2.1", "prompt")],
        "tool_output_hits": [hit("codex:t2:3.1", "tool_output")],
        "tool_output_has_more": more,
        "has_more": more,
        "page": page,
    }


class SearchTextMoreToolOutputTests(unittest.TestCase):
    """A cut list of tool output hits shows a hint in the plain text."""

    def test_cut_tool_output_shows_the_kind_hint(self) -> None:
        text = search_text(answer(True), ARGV)
        self.assertIn("codex:t2:3.1", text)
        self.assertIn(HINT, text)
        self.assertIn("--page 2", text)

    def test_cut_tool_output_on_page_two_names_page_three(self) -> None:
        text = search_text(answer(True, page=2), ARGV)
        self.assertIn(HINT, text)
        self.assertIn("--page 3", text)

    def test_whole_tool_output_shows_no_hint(self) -> None:
        text = search_text(answer(False), ARGV)
        self.assertIn("codex:t2:3.1", text)
        self.assertNotIn(HINT, text)

    def test_an_answer_without_the_field_shows_no_hint(self) -> None:
        out = answer(False)
        del out["tool_output_has_more"]
        self.assertNotIn(HINT, search_text(out, ARGV))


if __name__ == "__main__":
    unittest.main()
