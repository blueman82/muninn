"""Search filters and answer_citable for subagent tool output.

Synthetic store rows in a temp MUNINN_HOME only.
"""

from __future__ import annotations

import unittest
from typing import Any

from muninn import query
from tests.query_support import QueryCase


class SubagentOutputFilterTests(QueryCase):
    """Search finds and cites subagent tool output with no flag."""

    repo: int

    def setUp(self) -> None:
        super().setUp()
        self.repo = self.add_scope("/repo")

    def one(self, name: str, cls: str, text: str, **kw: Any) -> int:
        """Add one event in its own source and session.

        Args:
            name: The thread id of the new source.
            cls: The thread class of the source.
            text: The event text.
            **kw: Event overrides, as for ``add_event``.

        Returns:
            The event id.
        """
        kw.setdefault("kind", "tool_output")
        source = self.add_source(name, cls=cls)
        return self.add_event(source, self.repo, text, **kw)

    def citable(self, eid: int) -> object:
        """Open an event and return its ``answer_citable`` value.

        Args:
            eid: The event id.

        Returns:
            The value of ``answer_citable`` in the open answer.
        """
        opened = query.open_event(self.ro(), str(eid), roots={})
        return opened.get("answer_citable")

    def test_subagent_output_is_in_tool_output_hits(self) -> None:
        primary = self.one("p1", "primary", "marker primary output")
        sub = self.one("s1", "subagent", "marker subagent output")
        self.noise(self.repo)
        out = self.search("marker")
        by_id = {hit["id"]: hit for hit in out["tool_output_hits"]}
        self.assertEqual(set(by_id), {primary, sub})
        self.assertIs(by_id[sub]["answer_citable"], True)
        self.assertIs(by_id[primary]["answer_citable"], True)
        self.assertEqual(by_id[sub].get("class"), "subagent")
        self.assertNotIn("class", by_id[primary])

    def test_kind_tool_output_gives_subagent_output(self) -> None:
        primary = self.one("p1", "primary", "marker primary output")
        sub = self.one("s1", "subagent", "marker subagent output")
        self.noise(self.repo)
        out = self.search("marker", kinds={"tool_output"})
        self.assertEqual(set(self.ranked_ids(out)), {primary, sub})
        for hit in out["hits"]:
            self.assertIs(hit["answer_citable"], True)

    def test_flagged_subagent_output_stays_out(self) -> None:
        good = self.one("s1", "subagent", "marker good output")
        marked = self.one("s2", "subagent", "marker flagged one", flags=1)
        replay = self.one("s3", "subagent", "marker replayed one", flags=8)
        self.noise(self.repo)
        out = self.search("marker")
        found = {hit["id"] for hit in out["tool_output_hits"]}
        self.assertIn(good, found)
        self.assertNotIn(marked, found)
        self.assertNotIn(replay, found)
        only = self.search("marker", kinds={"tool_output"})
        self.assertEqual(set(self.ranked_ids(only)), {good})

    def test_reviewer_and_other_output_stay_out(self) -> None:
        sub = self.one("s1", "subagent", "marker subagent output")
        review = self.one("r1", "reviewer", "marker reviewer output")
        other = self.one("o1", "other", "marker other output")
        self.noise(self.repo)
        out = self.search("marker")
        found = {hit["id"] for hit in out["tool_output_hits"]}
        self.assertEqual(found, {sub})
        only = self.search("marker", kinds={"tool_output"})
        self.assertEqual(set(self.ranked_ids(only)), {sub})
        wide = self.search(
            "marker", kinds={"tool_output"}, include_subagents=True
        )
        self.assertNotIn(review, self.ranked_ids(wide))
        self.assertNotIn(other, self.ranked_ids(wide))

    def test_kind_list_adds_only_subagent_output(self) -> None:
        output = self.one("s1", "subagent", "marker output")
        rest = {
            self.one(f"s{n}", "subagent", f"marker {kind} text", kind=kind)
            for n, kind in enumerate(
                ("reply", "prompt", "delegation", "tool_call", "harness"),
                start=2,
            )
        }
        self.noise(self.repo)
        kinds = set(query.ALL_KINDS)
        wide = self.search(
            "marker", kinds=kinds, include_subagents=True, limit=30
        )
        self.assertEqual(set(self.ranked_ids(wide)), rest | {output})
        plain = self.search("marker", kinds=kinds, limit=30)
        self.assertEqual(set(self.ranked_ids(plain)), {output})

    def test_default_hits_hold_no_subagent_event(self) -> None:
        prompt = self.one("p1", "primary", "marker prompt", kind="prompt")
        reply = self.one("s1", "subagent", "marker reply", kind="reply")
        output = self.one("s2", "subagent", "marker output")
        self.noise(self.repo)
        wide = self.search("marker", include_subagents=True)
        self.assertIn(reply, self.ranked_ids(wide))
        out = self.search("marker")
        self.assertEqual(self.ranked_ids(out), [prompt])
        found = {hit["id"] for hit in out["tool_output_hits"]}
        self.assertEqual(found, {output})

    def test_answer_citable_by_class_kind_and_flag(self) -> None:
        cases = (
            ("subagent", "tool_output", 0, True),
            ("primary", "tool_output", 0, True),
            ("subagent", "tool_output", 1, False),
            ("subagent", "tool_output", 8, False),
            ("subagent", "reply", 0, False),
            ("subagent", "prompt", 0, False),
            ("subagent", "delegation", 0, False),
            ("subagent", "tool_call", 0, False),
            ("subagent", "harness", 0, False),
            ("reviewer", "tool_output", 0, False),
            ("other", "tool_output", 0, False),
        )
        for n, (cls, kind, flags, want) in enumerate(cases):
            eid = self.one(
                f"c{n}", cls, f"case {n} text", kind=kind, flags=flags
            )
            with self.subTest(cls=cls, kind=kind, flags=flags):
                self.assertIs(self.citable(eid), want)

    def test_neighbours_and_timeline_follow_the_same_rule(self) -> None:
        main = self.add_source("t-main", session="root-1")
        self.add_event(main, self.repo, "the main prompt", ts="1")
        sub = self.add_source("t-sub", session="root-1", cls="subagent")
        reply = self.add_event(
            sub, self.repo, "sub reply", kind="reply", ts="2"
        )
        output = self.add_event(
            sub, self.repo, "sub output", kind="tool_output", ts="3"
        )
        opened = query.open_event(self.ro(), str(output), roots={}, context=5)
        self.assertIs(opened["answer_citable"], True)
        near = {n["id"]: n["answer_citable"] for n in opened["neighbours"]}
        self.assertEqual(near, {reply: False})
        timeline = query.session(self.ro(), "root-1")
        rows = {r["id"]: r["answer_citable"] for r in timeline["events"]}
        self.assertIs(rows[output], True)
        self.assertIs(rows[reply], False)


if __name__ == "__main__":
    unittest.main()
