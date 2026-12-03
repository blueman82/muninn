"""``muninn stats`` counts the AI sessions with no lookup in the call logs."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from tests.classify_claude_support import claude_rec
from tests.classify_support import codex_meta, reply
from tests.cli_support import CliCase
from tests.ingest_support import rollout
from tests.test_stats_ai_commands import line

FIELD = "sessions_without_lookups"
# A time in the past, so each session ends before now.
START = 1_700_000_000
ONE = "11111111-0000-7000-8000-000000000001"
TWO = "22222222-0000-7000-8000-000000000002"
SUB = "33333333-0000-7000-8000-000000000003"
CLAUDE = "44444444-0000-4000-8000-000000000004"
LONE = "55555555-0000-7000-8000-000000000005"
CURSOR_ROW = (
    "INSERT INTO source (provider, thread_id, session_root, thread_class,"
    " class_reason, replay_mode, root, path, first_line_sha256, ino, size,"
    " mtime_ns, classifier_version, first_seen, last_seen) VALUES"
    " ('cursor', 'cur-1', 'cur-1', 'primary', 'test', 'none',"
    " 'cursor-imports', 'cur-1.jsonl', '', 1, 1, ?, 1, ?, ?)"
)


def tag(provider: str, ident: str) -> str:
    """Return the actor that the call log gives a session.

    Args:
        provider: ``claude`` or ``codex``.
        ident: Full id of the thread or session.

    Returns:
        The provider and the first 12 characters of the id.
    """
    return f"{provider}:{ident[:12]}"


class LookupGapTests(CliCase):
    """Indexed AI sessions with no lookup in the time of the call logs."""

    def indexed(
        self,
        tid: str,
        end: int,
        kind: str = "user",
        root: str = "",
        **extra: Any,
    ) -> None:
        """Index one Codex thread whose file changed last at ``end``."""
        meta = codex_meta(
            kind, tid, session_id=root or tid, cwd=str(self.repo), **extra
        )
        self.aged(self.write(rollout(tid), [meta, reply(1, "ok")]), end)

    def mode(self, tid: str) -> str:
        """Return the stored replay mode of one thread."""
        sql = "SELECT replay_mode FROM source WHERE thread_id = ?"
        return self.conn.execute(sql, (tid,)).fetchone()[0]

    def aged(self, path: Path, end: int) -> None:
        """Set the change time of a file, then index it."""
        os.utime(path, ns=(end * 10**9, end * 10**9))
        self.run_ingest()

    def log(self, *lines: str) -> None:
        """Write the current call log."""
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "calls.jsonl").write_text("\n".join(lines) + "\n")

    def report(self) -> Any:
        """Run ``stats`` as a person does and return ``ai_commands``."""
        code, out, _ = self.muninn("stats")
        self.assertEqual(code, 0, out)
        return out["ai_commands"]

    def test_a_session_with_a_lookup_does_not_count(self) -> None:
        self.indexed(ONE, START + 100)
        self.indexed(TWO, START + 100)
        self.log(
            line(tag("codex", ONE), START + 10, "search"),
            line(tag("codex", TWO), START + 20, "know list"),
        )
        found = self.report()
        self.assertEqual(found[FIELD], 0)
        self.assertEqual(found["sessions_total"], 2)
        self.assertEqual(found["sessions_with_lookups"], 2)

    def test_a_session_with_no_command_counts(self) -> None:
        self.indexed(ONE, START + 100)
        self.log(line("user", START))
        self.assertEqual(
            self.report(),
            {
                "sessions_total": 0,
                "sessions_with_lookups": 0,
                FIELD: 1,
                "sessions": [],
            },
        )

    def test_a_session_with_only_other_commands_counts(self) -> None:
        self.indexed(ONE, START + 100)
        self.log(
            line(tag("codex", ONE), START + 10, "doctor"),
            line(tag("codex", ONE), START + 20, "know"),
        )
        found = self.report()
        self.assertEqual(found[FIELD], 1)
        self.assertEqual(found["sessions_total"], 1)
        self.assertEqual(found["sessions_with_lookups"], 0)

    def test_a_session_before_the_log_time_does_not_count(self) -> None:
        self.indexed(ONE, START - 1)
        self.log(line("user", START), line("user", START + 500))
        self.assertEqual(self.report()[FIELD], 0)
        self.indexed(TWO, START)
        self.assertEqual(self.report()[FIELD], 1)

    def test_the_older_log_file_starts_the_log_time(self) -> None:
        self.indexed(ONE, START + 100)
        self.log(line("user", START + 200))
        self.assertEqual(self.report()[FIELD], 0)
        older = self.home / "calls.jsonl.1"
        older.write_text(line("user", START) + "\n")
        self.assertEqual(self.report()[FIELD], 1)

    def test_a_subagent_source_is_no_session(self) -> None:
        self.indexed(ONE, START + 100)
        self.indexed(SUB, START + 100, "subagent", ONE)
        self.indexed(TWO, START + 100, "subagent", LONE)
        self.log(line("user", START))
        self.assertEqual(self.report()[FIELD], 1)
        self.log(line("user", START), line(tag("codex", SUB), START + 10))
        self.assertEqual(self.report()[FIELD], 0)

    def test_two_primary_sources_of_one_session_count_once(self) -> None:
        self.indexed(ONE, START + 100)
        self.indexed(TWO, START + 100, "user", ONE)
        self.log(line("user", START))
        self.assertEqual(self.report()[FIELD], 1)
        self.log(line("user", START), line(tag("codex", TWO), START + 10))
        self.assertEqual(self.report()[FIELD], 0)

    def test_the_newest_source_gives_the_activity_time(self) -> None:
        self.indexed(ONE, START - 1)
        self.indexed(TWO, START + 100, "user", ONE)
        self.log(line("user", START))
        self.assertEqual(self.report()[FIELD], 1)
        self.indexed(SUB, START + 100)
        self.indexed(LONE, START - 1, "user", SUB)
        self.assertEqual(self.report()[FIELD], 2)

    def test_a_fork_replay_thread_is_no_session(self) -> None:
        self.indexed(ONE, START - 1)
        self.indexed(TWO, START + 100, forked_from_id=ONE)
        self.indexed(SUB, START + 100, forked_from_id="absent-parent")
        base = {
            "end_byte_offset": 1,
            "end_ordinal_exclusive": 2,
            "thread_id": ONE,
        }
        self.indexed(LONE, START + 100, forked_from_id=ONE, history_base=base)
        self.assertEqual(
            [self.mode(tid) for tid in (ONE, TWO, SUB, LONE)],
            ["none", "content_prefix", "unverified", "history_base"],
        )
        self.log(line("user", START))
        self.assertEqual(self.report()[FIELD], 0)

    def test_a_fork_in_a_session_counts_for_that_session(self) -> None:
        self.indexed(ONE, START - 1)
        self.indexed(TWO, START + 100, root=ONE, forked_from_id=ONE)
        self.assertEqual(self.mode(TWO), "content_prefix")
        self.log(line("user", START))
        self.assertEqual(self.report()[FIELD], 1)
        self.log(line("user", START), line(tag("codex", TWO), START + 10))
        self.assertEqual(self.report()[FIELD], 0)

    def test_other_thread_classes_and_cursor_do_not_count(self) -> None:
        self.indexed(ONE, START + 100, "guardian_review")
        self.indexed(TWO, START + 100, "unknown_kind")
        end = (START + 100) * 10**9
        with self.conn:
            self.conn.execute(CURSOR_ROW, (end, START, START))
        self.log(line("user", START))
        count = "SELECT count(*) FROM source WHERE provider = 'cursor'"
        self.assertEqual(self.conn.execute(count).fetchone()[0], 1)
        self.assertEqual(self.report()[FIELD], 0)

    def test_learning_and_hook_lines_are_no_lookups(self) -> None:
        self.indexed(ONE, START + 100)
        self.indexed(TWO, START + 100)
        self.log(
            line(tag("codex", ONE), START + 10, "search", learning=True),
            line(tag("codex", TWO), START + 20, "hook prompt"),
        )
        found = self.report()
        self.assertEqual(found[FIELD], 2)
        self.assertEqual(found["sessions_total"], 0)

    def test_a_claude_session_counts_by_its_own_provider(self) -> None:
        rows = [claude_rec("user", "hi", sessionId=CLAUDE)]
        name = f"-work-repo/{CLAUDE}.jsonl"
        self.aged(self.write(name, rows, "claude-projects"), START + 100)
        self.log(line("user", START))
        self.assertEqual(self.report()[FIELD], 1)
        self.log(line("user", START), line(tag("codex", CLAUDE), START + 10))
        self.assertEqual(self.report()[FIELD], 1)
        self.log(
            line("user", START),
            line(tag("claude", CLAUDE), START + 10, "open"),
        )
        self.assertEqual(self.report()[FIELD], 0)

    def test_an_empty_call_log_gives_zero(self) -> None:
        self.indexed(ONE, START + 100)
        self.assertEqual(self.report()[FIELD], 0)
        self.log('{"actor": "claude:aaa', "[1]", "")
        self.assertEqual(self.report()[FIELD], 0)

    def test_the_count_is_a_number_and_not_a_list(self) -> None:
        self.indexed(ONE, START + 100)
        self.log(line("user", START))
        self.assertIs(type(self.report()[FIELD]), int)
