"""Search, open and quote-check reach full tool output.

Synthetic provider trees and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest import mock

from muninn import hook, hook_retrieval, store
from muninn.cli_search_text import EMPTY, search_text
from muninn.hook_retrieval import RETRIEVAL_HINT
from muninn.review_windows import resume_line
from tests.classify_claude_support import claude_rec, tool_result, tool_use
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
from tests.cli_support import CliCase
from tests.ingest_support import TID, rollout

WORD = "zephyrquill"
MAIN = "-work-repo/sess-1.jsonl"
RESULTS = "-work-repo/sess-1/tool-results"
REVIEW = "0199cccc-0000-4000-8000-000000000003"
CHILD = "0199eeee-0000-4000-8000-000000000005"


def big_text() -> str:
    """Return an output of about 300 KiB with WORD on its last line.

    Returns:
        The output text.
    """
    row = "0123456789abcdef" * 4 + "\n"
    return row * (300 * 1024 // len(row)) + f"last line {WORD}\n"


def preview(name: str) -> str:
    """Return a persisted-output preview that names a saved file.

    Args:
        name: Base name of the saved file.

    Returns:
        The preview text that Claude Code writes in place of the output.
    """
    return (
        "<persisted-output>\n"
        "Output too large (300.0KB). Full output saved to: "
        f"/elsewhere/-work-repo/sess-1/tool-results/{name}\n\n"
        "Preview (first 2KB):\nhead of the output\n...\n"
        "</persisted-output>"
    )


class ToolOutputCase(CliCase):
    """A CLI case that closes its store connection for the CLI writers."""

    def setUp(self) -> None:
        super().setUp()
        self.conn.close()

    def claude_session(self, output: str) -> Path:
        """Write a Claude session that runs one Bash call.

        Args:
            output: The text of the tool result.

        Returns:
            The transcript path.
        """
        cwd = str(self.repo)
        call = tool_use("Bash", {"command": "cat big.txt"}, "toolu_9")
        records = [
            claude_rec("user", "please read the big file", cwd=cwd),
            claude_rec("assistant", [call], cwd=cwd),
            claude_rec("user", [tool_result("toolu_9", output)], cwd=cwd),
            claude_rec("assistant", "done reading", cwd=cwd),
        ]
        return self.write(MAIN, records, root="claude-projects")

    def ingest(self) -> None:
        """Run one ingest pass through the CLI and check its exit code."""
        code, out, _ = self.muninn("ingest")
        self.assertEqual(code, 0, out)

    def search(self, *argv: str) -> dict[str, Any]:
        """Search every project.

        Args:
            *argv: The query and more flags.

        Returns:
            The search answer.
        """
        code, out, _ = self.muninn("search", *argv, "--all-projects")
        self.assertEqual(code, 0, out)
        return out

    def full_text(self, ref: str) -> str:
        """Open an event page by page and join the pages.

        Args:
            ref: The event REF.

        Returns:
            The whole event text.
        """
        pages: list[str] = []
        offset = 0
        while True:
            _, out, _ = self.muninn("open", ref, "--offset", str(offset))
            pages.append(out["text"])
            if out["next_offset"] is None:
                return "".join(pages)
            offset = out["next_offset"]

    def rows(self, sql: str, *args: object) -> list[sqlite3.Row]:
        """Read rows with a read-only connection.

        Args:
            sql: The query.
            *args: Its parameters.

        Returns:
            The rows.
        """
        with closing(store.connect_ro(store.db_path(self.home))) as conn:
            return conn.execute(sql, args).fetchall()


class SearchTests(ToolOutputCase):
    """Tool output hits come in their own list and an AI may cite them."""

    def test_default_search_lists_tool_output_apart(self) -> None:
        self.claude_session(big_text())
        self.ingest()
        out = self.search(WORD)
        found = out["tool_output_hits"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["kind"], "tool_output")
        self.assertIs(found[0]["answer_citable"], True)
        kinds = {hit["kind"] for hit in out["hits"]}
        self.assertNotIn("tool_output", kinds)
        prompt = self.search("please read")
        self.assertIn("prompt", {hit["kind"] for hit in prompt["hits"]})

    def test_kind_tool_output_gives_only_tool_output(self) -> None:
        self.claude_session(f"plain output {WORD} with please read\n")
        self.ingest()
        out = self.search(f"{WORD} please", "--kind", "tool_output")
        self.assertTrue(out["hits"])
        for hit in out["hits"]:
            self.assertEqual(hit["kind"], "tool_output")
        self.assertEqual(out.get("tool_output_hits", []), [])

    def test_open_pages_give_the_full_output(self) -> None:
        big = big_text()
        self.claude_session(big)
        self.ingest()
        ref = self.search(WORD)["tool_output_hits"][0]["ref"]
        self.assertEqual(self.full_text(ref), big)
        code, out, _ = self.muninn("quote-check", ref, f"last line {WORD}")
        self.assertEqual(code, 0, out)
        self.assertIs(out["match"], True)

    def test_open_raw_gives_the_whole_archived_line(self) -> None:
        big = big_text()
        self.claude_session(big)
        self.ingest()
        ref = self.search(WORD)["tool_output_hits"][0]["ref"]
        code, out, _ = self.muninn("open", ref, "--raw")
        self.assertEqual(code, 0, out)
        record = json.loads(out["raw"])
        self.assertIsInstance(record, dict)
        self.assertIn(WORD, out["raw"])
        self.assertGreater(len(out["raw"]), 300 * 1024)

    def test_open_raw_reads_no_transcript_file(self) -> None:
        self.claude_session(f"short output {WORD}\n")
        self.ingest()
        ref = self.search(WORD)["tool_output_hits"][0]["ref"]
        with closing(store.connect_rw(store.db_path(self.home))) as conn:
            conn.execute("DELETE FROM source_line")
        _, out, _ = self.muninn("open", ref, "--raw")
        self.assertNotIn("raw", out)
        self.assertEqual(out["text"], f"short output {WORD}\n")

    def test_plain_text_search_shows_tool_output_hits(self) -> None:
        hit = {
            "ref": "claude:sess-1:3.1",
            "kind": "tool_output",
            "provider": "claude",
            "ts": "2026-01-02T03:04:05.678Z",
            "snippet": f"«{WORD}»",
        }
        out: dict[str, Any] = {
            "hits": [],
            "knowledge": [],
            "tool_output_hits": [hit],
            "page": 1,
        }
        text = search_text(out, ["search", WORD])
        self.assertNotEqual(text, EMPTY)
        self.assertIn("claude:sess-1:3.1", text)

    def test_retrieval_hint_names_the_tool_output_list(self) -> None:
        self.assertIn("tool_output_hits", RETRIEVAL_HINT)
        self.assertIn("--kind tool_output", RETRIEVAL_HINT)


class SavedOutputTests(ToolOutputCase):
    """A persisted-output preview gives the full saved file."""

    def test_saved_file_gives_the_full_output(self) -> None:
        big = big_text()
        folder = self.roots["claude-projects"] / RESULTS
        folder.mkdir(parents=True)
        (folder / "toolu_9.txt").write_text(big)
        self.claude_session(preview("toolu_9.txt"))
        self.ingest()
        found = self.search(WORD)["tool_output_hits"]
        self.assertEqual(len(found), 1)
        self.assertEqual(self.full_text(found[0]["ref"]), big)

    def test_symlinked_saved_file_is_not_followed(self) -> None:
        outside = self.tmp / "outside.txt"
        outside.write_text(f"outside text {WORD}\n")
        folder = self.roots["claude-projects"] / RESULTS
        folder.mkdir(parents=True)
        (folder / "toolu_9.txt").symlink_to(outside)
        self.claude_session(preview("toolu_9.txt"))
        self.ingest()
        self.assertEqual(self.search(WORD)["tool_output_hits"], [])
        texts = [
            row[0]
            for row in self.rows(
                "SELECT text FROM event WHERE kind = 'tool_output'"
            )
        ]
        self.assertEqual(len(texts), 1)
        self.assertIn("persisted-output", texts[0])
        self.assertNotIn(WORD, texts[0])


class ScopeAndCapTests(ToolOutputCase):
    """tool_output_hits holds at most 5 hits and obeys the scope."""

    def test_tool_output_hits_hold_at_most_five(self) -> None:
        records = [
            codex_meta("user", TID, cwd=str(self.repo)),
            user_msg(1, "run seven commands"),
        ]
        for n in range(7):
            call = f"c{n}"
            number = 2 + 2 * n
            run = function_call(number, "exec_command", EXEC_ARGS, call)
            records.append(run)
            text = f"out {n} {WORD}\n"
            records.append(fc_output(number + 1, call, text))
        self.write(rollout(TID), records)
        self.ingest()
        found = self.search(WORD)["tool_output_hits"]
        self.assertEqual(len(found), 5)

    def test_tool_output_hits_follow_the_project_scope(self) -> None:
        self.claude_session(f"inside output {WORD}\n")
        elsewhere = str(self.tmp / "elsewhere-project")
        other = [
            codex_meta("user", TID, cwd=elsewhere),
            user_msg(1, "run it"),
            function_call(2, "exec_command", EXEC_ARGS, "c1"),
            fc_output(3, "c1", f"outside output {WORD}\n"),
        ]
        self.write(rollout(TID), other)
        self.ingest()
        code, out, _ = self.muninn("search", WORD)
        self.assertEqual(code, 0, out)
        texts = " ".join(hit["snippet"] for hit in out["tool_output_hits"])
        self.assertIn("inside", texts)
        self.assertNotIn("outside", texts)
        wide = self.search(WORD)["tool_output_hits"]
        self.assertEqual(len(wide), 2)


class ReplayTests(ToolOutputCase):
    """Muninn stores inherited history with flag 8 and never finds it."""

    def fork(self) -> None:
        """Write a parent thread and a subagent that replays its history."""
        parent = [
            codex_meta("user", PARENT, cwd=str(self.repo)),
            user_msg(1, f"parent prompt {WORD}"),
            function_call(2, "exec_command", EXEC_ARGS, "c1"),
            fc_output(3, "c1", f"parent output {WORD}\n"),
        ]
        self.write(rollout(PARENT), parent)
        child = [
            subagent_meta(CHILD, 4, cwd=str(self.repo)),
            user_msg(1, f"parent prompt {WORD}"),
            function_call(2, "exec_command", EXEC_ARGS, "c1"),
            fc_output(3, "c1", f"parent output {WORD}\n"),
            user_msg(4, "own words of the child"),
        ]
        self.write(rollout(CHILD), child)

    def test_replayed_events_carry_flag_8(self) -> None:
        self.fork()
        self.ingest()
        got = self.rows(
            "SELECT s.thread_id, e.flags FROM event e"
            " JOIN source s ON s.id = e.source_id"
            " WHERE e.text LIKE ? AND s.thread_id = ?",
            f"%{WORD}%",
            CHILD,
        )
        self.assertTrue(got, "the child has stored rows with the word")
        for _, flags in got:
            self.assertTrue(flags & 8)

    def test_search_skips_replayed_events(self) -> None:
        self.fork()
        self.ingest()
        out = self.search(WORD)
        refs = [hit["ref"] for hit in out["hits"] + out["tool_output_hits"]]
        self.assertTrue(refs)
        for ref in refs:
            self.assertNotIn(CHILD, ref)
        for hit in out["hits"] + out["tool_output_hits"]:
            self.assertIs(hit["answer_citable"], True)

    def test_erased_text_stays_out_of_a_replaying_copy(self) -> None:
        self.fork()
        self.ingest()
        code, out, _ = self.muninn("erase", "--match", WORD, "--yes")
        self.assertEqual(code, 0, out)
        self.ingest()
        code, out, _ = self.muninn("ingest", "--full")
        self.assertEqual(code, 0, out)
        got = self.rows(
            "SELECT count(*) FROM event WHERE text LIKE ?", f"%{WORD}%"
        )
        self.assertEqual(got[0][0], 0)
        out = self.search(WORD)
        self.assertEqual(out["hits"], [])
        self.assertEqual(out["tool_output_hits"], [])


class HookAndLearnTests(ToolOutputCase):
    """Hooks and learning never take tool output."""

    def test_prompt_hook_pushes_no_tool_output(self) -> None:
        self.claude_session(f"output with {WORD}\n")
        self.ingest()
        self.assertEqual(len(self.search(WORD)["tool_output_hits"]), 1)
        payload = {
            "hook_event_name": "UserPromptSubmit",
            "cwd": str(self.repo),
            "session_id": "sess-now",
            "prompt": f"what did the file say about {WORD}",
        }
        out = hook.prompt_submit(payload, "claude", self.env)
        self.assertNotIn(WORD, json.dumps(out))
        self.assertEqual(out, hook_retrieval.advisory_output(payload))

    def test_learning_cursor_ignores_tool_output_lines(self) -> None:
        self.claude_session(f"output with {WORD}\n")
        self.ingest()
        kinds = self.rows("SELECT kind FROM event WHERE line = 3")
        self.assertEqual([row[0] for row in kinds], ["tool_output"])
        budget = mock.Mock(sqlite_progress=lambda: 0)
        path = store.db_path(self.home)
        with closing(store.connect_ro(path)) as conn:
            source = conn.execute("SELECT * FROM source").fetchone()
            progress = conn.execute(
                "SELECT 1 AS eligible_line, 3 AS examined_line"
            ).fetchone()
            line = resume_line(conn, source, progress, budget)
        self.assertEqual(line, 1)


class IngestTests(ToolOutputCase):
    """Ingest keeps long lines, links stdin output and reviewer threads."""

    def test_line_above_8_mib_is_kept_whole(self) -> None:
        long_reply = "y" * (9 * 1024 * 1024) + f" {WORD}"
        self.session(TID, "a prompt before the long reply", long_reply)
        self.ingest()
        got = self.rows("SELECT text FROM event WHERE kind = 'reply'")
        self.assertEqual([row[0] for row in got], [long_reply])
        issues = self.rows("SELECT count(*) FROM source_issue")
        self.assertEqual(issues[0][0], 0)

    def test_write_stdin_output_links_to_the_exec_call(self) -> None:
        stdin = json.dumps({"session_id": 7, "chars": ""})
        running = "Process running with session ID 7\nOutput:\nfirst\n"
        records = [
            codex_meta("user", TID, cwd=str(self.repo)),
            user_msg(1, "run the long job"),
            function_call(2, "exec_command", EXEC_ARGS, "c1"),
            fc_output(3, "c1", running),
            function_call(4, "write_stdin", stdin, "c2"),
            fc_output(5, "c2", f"Output:\n{WORD}\n"),
            reply(6, "the job ended"),
        ]
        self.write(rollout(TID), records)
        self.ingest()
        call = self.rows(
            "SELECT id FROM event WHERE kind = 'tool_call' AND line = 3"
        )
        later = self.rows(
            "SELECT parent_event_id FROM event"
            " WHERE kind = 'tool_output' AND line = 6"
        )
        self.assertEqual(len(call), 1)
        self.assertEqual([row[0] for row in later], [call[0][0]])

    def test_reviewer_thread_gets_events(self) -> None:
        records = [
            codex_meta("guardian_review", REVIEW, cwd=str(self.repo)),
            user_msg(1, "review this change"),
            reply(2, "the change looks fine"),
        ]
        self.write(rollout(REVIEW), records)
        self.ingest()
        got = self.rows(
            "SELECT s.thread_class, count(e.id) FROM source s"
            " JOIN event e ON e.source_id = s.id WHERE s.thread_id = ?"
            " GROUP BY s.id",
            REVIEW,
        )
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], "reviewer")
        self.assertGreaterEqual(got[0][1], 2)


if __name__ == "__main__":
    unittest.main()
