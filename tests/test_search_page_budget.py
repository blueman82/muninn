"""Search pages keep room for event hits next to tool output."""

from __future__ import annotations

import json
from typing import Any

from muninn.query.constants import ALL_KINDS
from muninn.query.paging import OUTPUT_LIMIT
from tests.query_support import QueryCase

BUDGET = 1100  # bytes of json.dumps(tool_output_hits) on a page
FLOOR = 40  # shortest snippet that the budget makes


def wire_size(result: dict[str, Any]) -> int:
    """Return the bytes that the CLI prints for one search answer.

    Args:
        result: A search answer.

    Returns:
        The size of the JSON line with the fields that the CLI adds.
    """
    envelope = {"index_age_s": None, "poller": "stale"}
    line = json.dumps(envelope | result | {"logged": False}) + "\n"
    return len(line.encode())


def tool_bytes(result: dict[str, Any]) -> int:
    """Return the JSON size of the tool output hits of an answer.

    Args:
        result: A search answer.

    Returns:
        The bytes of ``json.dumps`` of ``tool_output_hits``.
    """
    return len(json.dumps(result["tool_output_hits"]).encode())


def refs(found: list[dict[str, Any]]) -> list[str]:
    """Return the refs of a list of hits, in order.

    Args:
        found: Rendered hits.

    Returns:
        One ref for each hit.
    """
    return [hit["ref"] for hit in found]


class PageBudgetTests(QueryCase):
    """Tool output gives up space on a page when event hits remain."""

    repo: int

    def setUp(self) -> None:
        super().setUp()
        self.repo = self.add_scope("/repo")

    def add_tool(self, name: str, text: str, cwd: str | None = None) -> None:
        """Add one tool output event in its own primary session.

        Args:
            name: The thread id of the new session.
            text: The tool output text.
            cwd: The working directory of the event, if any.
        """
        source = self.add_source(name)
        self.add_event(source, self.repo, text, kind="tool_output", cwd=cwd)

    def add_prompts(self, count: int) -> list[str]:
        """Add prompts that match ``zebra``, one session each.

        Args:
            count: How many prompts to add.

        Returns:
            The refs of the prompts in rank order.
        """
        made: list[str] = []
        for i in range(count):
            source = self.add_source(f"e{i:02d}")
            text = "zebra " + "雪" * 100 + f" {i:02d}"
            self.add_event(source, self.repo, text)
            made.append(f"codex:e{i:02d}:1.1")
        return made

    def pages(self) -> list[dict[str, Any]]:
        """Fetch each page of a search for ``zebra`` and check its size.

        Returns:
            The pages in order, up to the first page with no more hits.
        """
        found: list[dict[str, Any]] = []
        for number in range(1, 40):
            result = self.search("zebra", page=number, limit=10)
            self.assertNotIn("error", result)
            self.assertLessEqual(wire_size(result), OUTPUT_LIMIT)
            self.assertEqual(result["stages"]["returned"], len(result["hits"]))
            found.append(result)
            if not result["has_more"]:
                return found
        raise self.failureException("pagination did not end")

    def check_flow(
        self,
        pages: list[dict[str, Any]],
        tools: list[str],
        events: list[str],
    ) -> None:
        """Check that each hit of a search is on one page, in order.

        Args:
            pages: Each page of the search, in order.
            tools: The refs of each tool output hit, in rank order.
            events: The refs of each event hit, in rank order.
        """
        self.assertEqual([h["ref"] for p in pages for h in p["hits"]], events)
        moved = [h["ref"] for p in pages for h in p["tool_output_hits"]]
        self.assertEqual(moved, tools)
        for i, page in enumerate(pages):
            later = pages[i + 1 :]
            self.assertTrue(page["hits"] or page["tool_output_hits"])
            more = any(p["tool_output_hits"] for p in later)
            self.assertIs(page["tool_output_has_more"], more)
            self.assertIs(page["has_more"], bool(later))
            if page["hits"] or any(p["hits"] for p in later):
                self.assertLessEqual(tool_bytes(page), BUDGET)
        last = self.search("zebra", page=len(pages) + 1, limit=10)
        self.assertNotIn("error", last)
        self.assertEqual(last["hits"], [])
        self.assertEqual(last["tool_output_hits"], [])
        self.assertIs(last["has_more"], False)
        self.assertIs(last["tool_output_has_more"], False)

    def test_first_page_shows_event_hits_beside_tool_output(self) -> None:
        note = "zebra " + "x" * 290
        ids = [self.add_note(self.repo, note) for _ in range(3)]
        for i in range(5):
            self.add_tool(f"t{i}", "zebra " * (5 - i) + "雪" * 130)
        tools = refs(self.search("zebra")["tool_output_hits"])
        self.assertEqual(len(tools), 5)
        expected = self.add_prompts(12)
        pages = self.pages()
        first = pages[0]
        self.assertIn("tool_output_has_more", first)
        self.assertTrue(first["hits"])
        self.assertTrue(first["tool_output_hits"])
        self.assertLessEqual(tool_bytes(first), BUDGET)
        self.assertIs(first["tool_output_has_more"], True)
        self.assertEqual([k["id"] for k in first["knowledge"]], ids[::-1])
        for preview in first["knowledge"]:
            self.assertIsInstance(preview["revision"], int)
            self.assertTrue(preview["evidence_refs"])
        for page in pages[1:]:
            self.assertEqual(page["knowledge"], [])
        self.check_flow(pages, tools, expected)

    def test_cut_tool_output_hits_come_on_later_pages(self) -> None:
        for i in range(5):
            self.add_tool(f"t{i}", "zebra " * (5 - i) + "x" * 400)
        before = self.search("zebra")
        tools = refs(before["tool_output_hits"])
        whole = {h["ref"]: h["snippet"] for h in before["tool_output_hits"]}
        expected = self.add_prompts(3)
        pages = self.pages()
        self.assertGreater(len(pages), 1)
        self.assertIs(pages[0]["tool_output_has_more"], True)
        self.check_flow(pages, tools, expected)
        for page in pages:
            for hit in page["tool_output_hits"]:
                self.assertTrue(whole[hit["ref"]].startswith(hit["snippet"]))
                self.assertGreaterEqual(len(hit["snippet"]), FLOOR)

    def test_rest_of_tool_output_uses_a_page_with_no_event_hit_left(
        self,
    ) -> None:
        cwd = "/repo/" + "d" * 250
        for i in range(5):
            self.add_tool(f"t{i}", "zebra " * (5 - i) + "x" * 300, cwd=cwd)
        before = self.search("zebra")
        tools = refs(before["tool_output_hits"])
        whole = {h["ref"]: h["snippet"] for h in before["tool_output_hits"]}
        expected = self.add_prompts(1)
        pages = self.pages()
        self.assertEqual(len(pages), 2)
        self.assertEqual(refs(pages[0]["hits"]), expected)
        rest = pages[1]
        self.assertEqual(rest["hits"], [])
        self.assertGreater(tool_bytes(rest), BUDGET)
        for hit in rest["tool_output_hits"]:
            self.assertFalse(hit.get("snippet_truncated"))
            self.assertEqual(hit["snippet"], whole[hit["ref"]])
        self.check_flow(pages, tools, expected)

    def test_shorter_snippets_come_before_fewer_hits(self) -> None:
        self.add_tool("t0", "zebra zebra " + "x" * 400)
        self.add_tool("t1", "zebra " + "x" * 400)
        before = self.search("zebra")
        self.assertGreater(tool_bytes(before), BUDGET)
        whole = {h["ref"]: h["snippet"] for h in before["tool_output_hits"]}
        self.add_prompts(1)
        after = self.search("zebra")
        found = after["tool_output_hits"]
        self.assertTrue(after["hits"])
        self.assertIs(after["tool_output_has_more"], False)
        self.assertIs(after["has_more"], False)
        self.assertEqual(refs(found), refs(before["tool_output_hits"]))
        self.assertLessEqual(tool_bytes(after), BUDGET)
        self.assertTrue(any(h.get("snippet_truncated") for h in found))
        for hit in found:
            self.assertGreaterEqual(len(hit["snippet"]), FLOOR)
            self.assertTrue(whole[hit["ref"]].startswith(hit["snippet"]))

    def test_the_longest_snippet_gets_shorter_first(self) -> None:
        self.add_tool("t0", "zebra zebra " + "x" * 600)
        self.add_tool("t1", "zebra tiny note")
        before = self.search("zebra")
        self.assertGreater(tool_bytes(before), BUDGET)
        whole = {h["ref"]: h["snippet"] for h in before["tool_output_hits"]}
        short = min(whole, key=lambda ref: len(whole[ref]))
        long = max(whole, key=lambda ref: len(whole[ref]))
        self.add_prompts(1)
        after = self.search("zebra")
        found = {h["ref"]: h for h in after["tool_output_hits"]}
        self.assertTrue(after["hits"])
        self.assertEqual(set(found), set(whole))
        self.assertLessEqual(tool_bytes(after), BUDGET)
        self.assertEqual(found[short]["snippet"], whole[short])
        self.assertFalse(found[short].get("snippet_truncated"))
        self.assertIs(found[long].get("snippet_truncated"), True)
        self.assertLess(len(found[long]["snippet"]), len(whole[long]))

    def test_last_tool_output_hits_leave_when_short_ones_do_not_fit(
        self,
    ) -> None:
        for i in range(5):
            self.add_tool(f"t{i}", "zebra " * (5 - i) + "x" * 400)
        before = self.search("zebra")
        self.assertEqual(before["hits"], [])
        self.assertIs(before["tool_output_has_more"], False)
        full = refs(before["tool_output_hits"])
        self.assertEqual(len(full), 5)
        self.add_prompts(3)
        after = self.search("zebra")
        kept = refs(after["tool_output_hits"])
        self.assertTrue(after["hits"])
        self.assertIs(after["tool_output_has_more"], True)
        self.assertIs(after["has_more"], True)
        self.assertTrue(kept)
        self.assertLess(len(kept), 5)
        self.assertEqual(kept, full[: len(kept)])
        self.assertLessEqual(tool_bytes(after), BUDGET)
        for hit in after["tool_output_hits"]:
            self.assertGreaterEqual(len(hit["snippet"]), FLOOR)

    def test_one_tool_output_hit_stays_when_it_alone_is_too_big(self) -> None:
        for i in range(2):
            self.add_tool(f"t{i}", "zebra", cwd="/repo/" + "d" * 1200)
        self.add_prompts(1)
        result = self.search("zebra")
        self.assertNotIn("error", result)
        self.assertTrue(result["hits"])
        self.assertEqual(len(result["tool_output_hits"]), 1)
        self.assertIs(result["tool_output_has_more"], True)
        self.assertIs(result["has_more"], True)
        self.assertLessEqual(wire_size(result), OUTPUT_LIMIT)

    def test_without_event_hits_tool_output_keeps_full_snippets(self) -> None:
        for i in range(5):
            self.add_tool(f"t{i}", "zebra " * (5 - i) + "x" * 400)
        result = self.search("zebra")
        self.assertEqual(result["hits"], [])
        self.assertEqual(len(result["tool_output_hits"]), 5)
        self.assertGreater(tool_bytes(result), BUDGET)
        for hit in result["tool_output_hits"]:
            self.assertFalse(hit.get("snippet_truncated"))

    def test_kind_search_has_no_tool_output_and_a_false_flag(self) -> None:
        self.add_tool("t0", "zebra output")
        self.add_prompts(1)
        result = self.search("zebra", kinds={"prompt"})
        self.assertTrue(result["hits"])
        self.assertEqual(result["tool_output_hits"], [])
        self.assertIs(result["tool_output_has_more"], False)

    def test_bad_kind_lists_the_valid_kinds(self) -> None:
        self.add_prompts(1)
        result = self.search("zebra", kinds={"replies"})
        self.assertEqual(result.get("error"), "bad_kind")
        self.assertEqual(result.get("valid_kinds"), list(ALL_KINDS))
