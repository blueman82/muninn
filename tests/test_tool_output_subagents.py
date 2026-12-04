"""Search, open and hooks reach the tool output of subagent threads.

Synthetic provider trees and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import json
import sqlite3
import unittest
from typing import Any

from muninn import hook, hook_retrieval
from tests.classify_claude_support import (
    SUB,
    claude_rec,
    tool_result,
    tool_use,
)
from tests.classify_support import (
    EXEC_ARGS,
    PARENT,
    codex_meta,
    fc_output,
    function_call,
    reply,
    subagent_meta,
    user_msg,
)
from tests.ingest_support import rollout
from tests.test_tool_output_search import (
    CHILD,
    REVIEW,
    WORD,
    ToolOutputCase,
)

ROWS_SQL = (
    "SELECT s.thread_class, e.flags & 9, e.line, e.part FROM event e"
    " JOIN source s ON s.id = e.source_id"
    " WHERE e.kind = 'tool_output' AND s.thread_id = ? ORDER BY e.line"
)


class SubagentCase(ToolOutputCase):
    """Builders for subagent, reviewer and replay threads."""

    def claude_child(self, output: str) -> None:
        """Write a Claude subagent thread that runs one Bash call.

        Args:
            output: The text of the tool result.
        """
        cwd = str(self.repo)
        call = tool_use("Bash", {"command": "cat notes.md"}, "toolu_5")
        result = tool_result("toolu_5", output)
        records = [
            claude_rec("user", "read the notes", sidechain=True, cwd=cwd),
            claude_rec("assistant", [call], sidechain=True, cwd=cwd),
            claude_rec("user", [result], sidechain=True, cwd=cwd),
            claude_rec("assistant", "notes read", sidechain=True, cwd=cwd),
        ]
        self.write(SUB, records, root="claude-projects")

    def codex_child(self) -> None:
        """Write a Codex parent and a subagent with own output and reply."""
        cwd = str(self.repo)
        parent = [
            codex_meta("user", PARENT, cwd=cwd),
            user_msg(1, "start the worker"),
        ]
        self.write(rollout(PARENT), parent)
        child = [
            subagent_meta(CHILD, 1, cwd=cwd),
            user_msg(1, "read the notes"),
            function_call(2, "exec_command", EXEC_ARGS, "c1"),
            fc_output(3, "c1", f"child output {WORD}\n"),
            reply(4, f"the notes name {WORD}"),
        ]
        self.write(rollout(CHILD), child)

    def reviewer(self) -> None:
        """Write a reviewer thread whose tool output has WORD."""
        records = [
            codex_meta("guardian_review", REVIEW, cwd=str(self.repo)),
            user_msg(1, "review this change"),
            function_call(2, "exec_command", EXEC_ARGS, "c1"),
            fc_output(3, "c1", f"reviewer output {WORD}\n"),
        ]
        self.write(rollout(REVIEW), records)

    def output_rows(self, thread: str) -> list[sqlite3.Row]:
        """Return the stored tool output rows of one thread.

        Args:
            thread: The thread id.

        Returns:
            Rows of class, held-back flags, line and part.
        """
        return self.rows(ROWS_SQL, thread)

    def refs(self, hits: list[dict[str, Any]], thread: str) -> list[str]:
        """Return the refs of the hits that belong to one thread.

        Args:
            hits: Search hits.
            thread: The thread id.

        Returns:
            The matching refs.
        """
        return [hit["ref"] for hit in hits if f":{thread}:" in hit["ref"]]


class SubagentSearchTests(SubagentCase):
    """A usual search finds and cites subagent tool output."""

    def test_claude_subagent_output_is_found_and_citable(self) -> None:
        self.claude_session("no match in the main output\n")
        self.claude_child(f"notes say {WORD}\n")
        self.ingest()
        got = self.rows(
            "SELECT s.thread_class, e.flags & 9 FROM event e"
            " JOIN source s ON s.id = e.source_id"
            " WHERE e.kind = 'tool_output' AND e.text LIKE ?",
            f"%{WORD}%",
        )
        self.assertEqual([tuple(row) for row in got], [("subagent", 0)])
        found = self.search(WORD)["tool_output_hits"]
        self.assertEqual(len(found), 1)
        hit = found[0]
        self.assertEqual(hit["kind"], "tool_output")
        self.assertEqual(hit.get("class"), "subagent")
        self.assertIs(hit["answer_citable"], True)
        code, out, _ = self.muninn("open", hit["ref"])
        self.assertEqual(code, 0, out)
        self.assertEqual(self.full_text(hit["ref"]), f"notes say {WORD}\n")
        self.assertIs(out["answer_citable"], True)

    def test_codex_subagent_output_is_found_and_citable(self) -> None:
        self.codex_child()
        self.ingest()
        got = self.output_rows(CHILD)
        self.assertEqual([tuple(row)[:2] for row in got], [("subagent", 0)])
        found = self.search(WORD)["tool_output_hits"]
        refs = self.refs(found, CHILD)
        self.assertEqual(len(refs), 1)
        (hit,) = [h for h in found if h["ref"] == refs[0]]
        self.assertEqual(hit.get("class"), "subagent")
        self.assertIs(hit["answer_citable"], True)
        self.assertEqual(self.full_text(refs[0]), f"child output {WORD}\n")

    def test_primary_output_stays_with_subagent_output(self) -> None:
        self.claude_session(f"primary output {WORD}\n")
        self.codex_child()
        self.ingest()
        found = self.search(WORD)["tool_output_hits"]
        self.assertEqual(len(found), 2)
        classes = sorted(hit.get("class", "primary") for hit in found)
        self.assertEqual(classes, ["primary", "subagent"])
        for hit in found:
            self.assertIs(hit["answer_citable"], True)

    def test_default_hits_hold_no_subagent_event(self) -> None:
        self.codex_child()
        self.ingest()
        wide = self.search(WORD, "--include-subagents")
        self.assertTrue(self.refs(wide["hits"], CHILD))
        out = self.search(WORD)
        self.assertEqual(self.refs(out["hits"], CHILD), [])
        self.assertTrue(self.refs(out["tool_output_hits"], CHILD))

    def test_kind_tool_output_includes_subagent_output(self) -> None:
        self.codex_child()
        self.ingest()
        out = self.search(WORD, "--kind", "tool_output")
        refs = self.refs(out["hits"], CHILD)
        self.assertEqual(len(refs), 1)
        for hit in out["hits"]:
            self.assertEqual(hit["kind"], "tool_output")
            self.assertIs(hit["answer_citable"], True)

    def test_kind_list_adds_only_subagent_output(self) -> None:
        self.codex_child()
        self.ingest()
        kinds = ("--kind", "tool_output,reply")
        wide = self.search(WORD, *kinds, "--include-subagents")
        mine = [h["kind"] for h in wide["hits"] if f":{CHILD}:" in h["ref"]]
        self.assertEqual(sorted(mine), ["reply", "tool_output"])
        out = self.search(WORD, *kinds)
        mine = [h["kind"] for h in out["hits"] if f":{CHILD}:" in h["ref"]]
        self.assertEqual(mine, ["tool_output"])


class HeldBackTests(SubagentCase):
    """Reviewer threads and replayed lines stay out."""

    def test_reviewer_output_stays_out(self) -> None:
        self.codex_child()
        self.reviewer()
        self.ingest()
        got = self.output_rows(REVIEW)
        self.assertEqual([tuple(row)[:2] for row in got], [("reviewer", 0)])
        out = self.search(WORD)
        self.assertTrue(self.refs(out["tool_output_hits"], CHILD))
        self.assertEqual(self.refs(out["tool_output_hits"], REVIEW), [])
        only = self.search(WORD, "--kind", "tool_output")
        self.assertTrue(self.refs(only["hits"], CHILD))
        self.assertEqual(self.refs(only["hits"], REVIEW), [])
        line, part = got[0][2], got[0][3]
        code, opened, _ = self.muninn("open", f"codex:{REVIEW}:{line}.{part}")
        self.assertEqual(code, 0, opened)
        self.assertIs(opened["answer_citable"], False)

    def test_replayed_subagent_output_stays_out(self) -> None:
        cwd = str(self.repo)
        parent = [
            codex_meta("user", PARENT, cwd=cwd),
            user_msg(1, "parent prompt"),
            function_call(2, "exec_command", EXEC_ARGS, "c1"),
            fc_output(3, "c1", f"parent output {WORD}\n"),
        ]
        self.write(rollout(PARENT), parent)
        child = [
            subagent_meta(CHILD, 4, cwd=cwd),
            user_msg(1, "parent prompt"),
            function_call(2, "exec_command", EXEC_ARGS, "c1"),
            fc_output(3, "c1", f"parent output {WORD}\n"),
            user_msg(4, "own task of the child"),
            function_call(5, "exec_command", EXEC_ARGS, "c2"),
            fc_output(6, "c2", f"child output {WORD}\n"),
        ]
        self.write(rollout(CHILD), child)
        self.ingest()
        got = [tuple(row)[:2] for row in self.output_rows(CHILD)]
        self.assertEqual(got, [("subagent", 8), ("subagent", 0)])
        found = self.search(WORD)["tool_output_hits"]
        refs = self.refs(found, CHILD)
        self.assertEqual(len(refs), 1)
        self.assertEqual(self.full_text(refs[0]), f"child output {WORD}\n")
        self.assertTrue(self.refs(found, PARENT))


class HookTests(SubagentCase):
    """The prompt hook pushes no subagent tool output."""

    def test_prompt_hook_pushes_no_subagent_output(self) -> None:
        self.codex_child()
        self.ingest()
        found = self.search(WORD)["tool_output_hits"]
        self.assertTrue(self.refs(found, CHILD))
        payload = {
            "hook_event_name": "UserPromptSubmit",
            "cwd": str(self.repo),
            "session_id": "sess-now",
            "prompt": f"what did the notes say about {WORD}",
        }
        out = hook.prompt_submit(payload, "claude", self.env)
        self.assertNotIn("child output", json.dumps(out))
        self.assertEqual(out, hook_retrieval.advisory_output(payload))


if __name__ == "__main__":
    unittest.main()
