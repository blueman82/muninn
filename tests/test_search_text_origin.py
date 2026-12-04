"""The plain search text names the label of an imported item."""

from __future__ import annotations

import unittest

from muninn.cli_search_text import search_text

ORIGIN = "a1b2c3d4e5f6"
LABEL = "Quokka"
ARGV = ["search", "word"]


def hit(**extra: object) -> dict[str, object]:
    """Return one search hit.

    Args:
        **extra: More fields.

    Returns:
        The hit as the JSON answer holds it.
    """
    return {
        "ts": "2026-12-01T10:00:00Z",
        "provider": "codex",
        "kind": "prompt",
        "ref": "codex:t1:2.1",
        "snippet": "a «word» here",
        **extra,
    }


def imported() -> dict[str, object]:
    """Return one hit of an imported origin.

    Returns:
        The hit with its origin and label.
    """
    return hit(ref=f"codex:t1:2.1@{ORIGIN}", origin=ORIGIN, origin_label=LABEL)


class SearchTextOriginTests(unittest.TestCase):
    """An imported hit or entry names its label, and a local one does not."""

    def test_an_imported_hit_names_its_label(self) -> None:
        out = {"hits": [imported()], "page": 1}
        self.assertIn(LABEL, search_text(out, ARGV))

    def test_an_imported_tool_output_hit_names_its_label(self) -> None:
        out = {"hits": [], "tool_output_hits": [imported()], "page": 1}
        self.assertIn(LABEL, search_text(out, ARGV))

    def test_imported_knowledge_names_its_label(self) -> None:
        entry = {
            "id": f"k1@{ORIGIN}",
            "text": "Use Python.",
            "origin": ORIGIN,
            "origin_label": LABEL,
        }
        out = {"hits": [], "knowledge": [entry], "page": 1}
        self.assertIn(LABEL, search_text(out, ARGV))

    def test_only_the_imported_hit_names_a_label(self) -> None:
        mine = hit(ref="codex:t2:3.1", origin="local", origin_label="local")
        out = {"hits": [mine, imported()], "page": 1}
        text = search_text(out, ARGV)
        self.assertIn(LABEL, text)
        self.assertIn("codex:t2:3.1", text)
        self.assertNotIn("local", text)


if __name__ == "__main__":
    unittest.main()
