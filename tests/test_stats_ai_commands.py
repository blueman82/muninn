"""``muninn stats`` counts the muninn commands of each AI session."""

from __future__ import annotations

import json
import os
from typing import Any

from tests.classify_support import codex_meta, reply
from tests.cli_support import CliCase
from tests.ingest_support import TID, rollout
from tests.learner_run_support import ROOT, LearnerRunCase

MAIN = "bbbbbbbb-0000-7000-8000-000000000001"
SUB = "dddddddd-0000-7000-8000-000000000002"
LOOKUPS = (
    "search",
    "open",
    "quote-check",
    "sessions",
    "session",
    "know list",
    "know show",
    "know search",
    "know context",
    "know unresolved",
)
OTHERS = (
    "stats",
    "doctor",
    "compact",
    "ingest",
    "erase",
    "recall-review",
    "know",
    "know propose",
    "know retract",
    "know decision",
    "learn request",
    "learn list",
)
EMPTY = {
    "sessions_total": 0,
    "sessions_with_lookups": 0,
    "sessions_without_lookups": 0,
    "sessions": [],
}


def line(
    actor: str, at: float, cmd: str = "search", learning: bool = False
) -> str:
    """Return one call-log line.

    Args:
        actor: Calling session.
        at: Time of the call.
        cmd: Command name.
        learning: Mark the line as one of a learning run.

    Returns:
        The JSON line.
    """
    record: dict[str, object] = {"actor": actor, "at": at, "cmd": cmd}
    if learning:
        record["learning"] = True
    return json.dumps(record)


def entry(
    actor: str, last: float, lookups: int, by: dict[str, int]
) -> dict[str, object]:
    """Return the expected report entry of one session.

    Args:
        actor: Calling session.
        last: Time of the newest command.
        lookups: Expected count of lookups.
        by: Expected count for each command name.

    Returns:
        The entry, with ``commands`` as the sum of ``by``.
    """
    return {
        "actor": actor,
        "commands": sum(by.values()),
        "lookups": lookups,
        "by_command": by,
        "last_at": last,
    }


class AiCommandStatsTests(CliCase):
    """Counts per AI session, from the actor field of the call logs."""

    def report(self) -> Any:
        """Run ``stats`` as a person does and return ``ai_commands``."""
        code, out, _ = self.muninn("stats")
        self.assertEqual(code, 0, out)
        return out["ai_commands"]

    def logs(self, old: list[str], new: list[str]) -> None:
        """Write the rotated and the current call log."""
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "calls.jsonl.1").write_text("\n".join(old) + "\n")
        (self.home / "calls.jsonl").write_text("\n".join(new) + "\n")

    def test_two_sessions_are_counted_apart(self) -> None:
        old = [line("claude:aaa", 1.0), '{"actor": "claude:aaa', "[1]"]
        new = [
            line("codex:bbb", 2.0, "open"),
            line("claude:aaa", 3.0, "know"),
            line("claude:aaa", 4.0, "stats"),
            line("user", 5.0),
            line("claude:aaa", 6.0, "hook prompt"),
            line("claude:hookonly", 7.0, "hook session-start"),
            line("codex:bbb", 8.0, "hook session-end"),
        ]
        self.logs(old, new)
        aaa = {"search": 1, "know": 1, "stats": 1}
        self.assertEqual(
            self.report(),
            {
                "sessions_total": 2,
                "sessions_with_lookups": 2,
                "sessions_without_lookups": 0,
                "sessions": [
                    entry("claude:aaa", 4.0, 1, aaa),
                    entry("codex:bbb", 2.0, 1, {"open": 1}),
                ],
            },
        )

    def test_lookups_are_counted_apart_from_checks(self) -> None:
        names = ["search", "stats", "know show", "stats", "search", "stats"]
        self.logs(
            [],
            [line("claude:aaa", float(n), c) for n, c in enumerate(names)],
        )
        by = {"search": 2, "know show": 1, "stats": 3}
        self.assertEqual(
            self.report(),
            {
                "sessions_total": 1,
                "sessions_with_lookups": 1,
                "sessions_without_lookups": 0,
                "sessions": [entry("claude:aaa", 5.0, 3, by)],
            },
        )

    def test_a_session_with_only_doctor_has_no_lookups(self) -> None:
        self.logs(
            [],
            [
                line("codex:ddd", 1.0, "doctor"),
                line("claude:aaa", 2.0, "open"),
            ],
        )
        self.assertEqual(
            self.report(),
            {
                "sessions_total": 2,
                "sessions_with_lookups": 1,
                "sessions_without_lookups": 0,
                "sessions": [
                    entry("claude:aaa", 2.0, 1, {"open": 1}),
                    entry("codex:ddd", 1.0, 0, {"doctor": 1}),
                ],
            },
        )

    def test_each_lookup_name_counts_and_no_other(self) -> None:
        names = LOOKUPS + OTHERS
        self.logs(
            [],
            [line("codex:eee", float(n), c) for n, c in enumerate(names)],
        )
        found = self.report()
        self.assertEqual(found["sessions_with_lookups"], 1)
        self.assertEqual(
            found["sessions"],
            [
                entry(
                    "codex:eee",
                    float(len(names) - 1),
                    len(LOOKUPS),
                    dict.fromkeys(names, 1),
                )
            ],
        )

    def test_hook_and_learning_lines_count_for_nothing(self) -> None:
        self.logs(
            [],
            [
                line("claude:aaa", 1.0, "hook prompt"),
                line("claude:aaa", 2.0, "search", learning=True),
                line("claude:aaa", 3.0, "stats"),
                line("codex:fff", 4.0, "hook session-start"),
                line("codex:fff", 5.0, "know show", learning=True),
            ],
        )
        self.assertEqual(
            self.report(),
            {
                "sessions_total": 1,
                "sessions_with_lookups": 0,
                "sessions_without_lookups": 0,
                "sessions": [entry("claude:aaa", 3.0, 0, {"stats": 1})],
            },
        )

    def test_subagent_commands_count_for_their_session(self) -> None:
        for tid, kind in ((MAIN, "user"), (SUB, "subagent")):
            meta = codex_meta(kind, tid, session_id=MAIN, cwd=str(self.repo))
            self.write(rollout(tid), [meta, reply(1, "ok")])
        self.run_ingest()
        self.logs(
            [],
            [
                line(f"codex:{MAIN[:12]}", 1.0),
                line(f"codex:{SUB[:12]}", 2.0),
                line("codex:unknown-tag", 0.5),
            ],
        )
        main = entry(f"codex:{MAIN[:12]}", 2.0, 2, {"search": 2})
        other = entry("codex:unknown-tag", 0.5, 1, {"search": 1})
        self.assertEqual(
            self.report(),
            {
                "sessions_total": 2,
                "sessions_with_lookups": 2,
                "sessions_without_lookups": 0,
                "sessions": [main, other],
            },
        )

    def test_lists_the_last_twenty_and_counts_them_all(self) -> None:
        self.logs([], [line(f"codex:s{n}", float(n)) for n in range(1, 24)])
        found = self.report()
        self.assertEqual(found["sessions_total"], 23)
        self.assertEqual(found["sessions_with_lookups"], 23)
        self.assertEqual(
            [s["actor"] for s in found["sessions"]],
            [f"codex:s{n}" for n in range(23, 3, -1)],
        )

    def test_no_ai_commands_gives_an_empty_report(self) -> None:
        self.logs([], [line("user", 1.0)])
        self.assertEqual(self.report(), EMPTY)

    def test_real_commands_of_two_sessions_and_a_person(self) -> None:
        claude = {"CLAUDE_CODE_SESSION_ID": "aaaaaaaa-0000-1111"}
        codex = {"CODEX_THREAD_ID": "bbbbbbbb-0000-2222"}
        for env in (claude, claude, codex, {}):
            self.muninn("sessions", env=env)
        self.muninn("doctor", env=codex)
        found = self.report()
        self.assertEqual(found["sessions_total"], 2)
        self.assertEqual(found["sessions_with_lookups"], 2)
        self.assertEqual(
            {
                s["actor"]: (s["commands"], s["lookups"], s["by_command"])
                for s in found["sessions"]
            },
            {
                "claude:aaaaaaaa-000": (2, 2, {"sessions": 2}),
                "codex:bbbbbbbb-000": (2, 1, {"sessions": 1, "doctor": 1}),
            },
        )
        log = (self.home / "calls.jsonl").read_text()
        self.assertNotIn("learning", log)

    def test_the_report_holds_no_query_text(self) -> None:
        claude = {"CLAUDE_CODE_SESSION_ID": "aaaaaaaa-0000-1111"}
        self.muninn("search", "zebrasecretword", env=claude)
        found = self.report()
        self.assertEqual(found["sessions_with_lookups"], 1)
        self.assertNotIn("zebrasecretword", json.dumps(found))


class LearningRunStatsTests(LearnerRunCase):
    """The commands of a learning run stay logged and are not counted."""

    def check_run_is_marked(self, provider: str, variable: str) -> None:
        """Run one learning run that reads, then check its log and counts."""
        launcher = str(ROOT / "bin" / "muninn")
        flags = ["--session", TID, "--all-projects"]
        self.set_plan(search=[launcher, "search", "zebra", *flags])
        self.queue("use zebra storage", "ok")
        self.provider(provider)
        # The real model program gives its commands a session id.
        os.environ[variable] = "learner-run"
        self.drain()
        found = json.loads((self.tmp / "searched.json").read_text())
        self.assertTrue(found["hits"], found)
        self.assertTrue(found["logged"], found)
        log = (self.home / "calls.jsonl").read_text().splitlines()
        records = [json.loads(x) for x in log]
        searches = [r for r in records if r.get("cmd") == "search"]
        self.assertTrue(searches)
        self.assertTrue(all(r.get("learning") is True for r in searches))
        del os.environ[variable]
        code, out, _ = self.muninn("stats")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["ai_commands"], EMPTY)
        self.assertGreaterEqual(
            out["retrieval_outcomes"]["search"]["calls"], 1
        )

    def test_claude_learning_run_is_marked(self) -> None:
        self.check_run_is_marked("claude", "CLAUDE_CODE_SESSION_ID")

    def test_codex_learning_run_is_marked(self) -> None:
        self.check_run_is_marked("codex", "CODEX_THREAD_ID")
