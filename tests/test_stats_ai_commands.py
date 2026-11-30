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


def line(actor: str, at: float, cmd: str = "search") -> str:
    """Return one call-log line.

    Args:
        actor: Calling session.
        at: Time of the call.
        cmd: Command name.

    Returns:
        The JSON line.
    """
    return json.dumps({"actor": actor, "at": at, "cmd": cmd})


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
        self.assertEqual(
            self.report(),
            {
                "sessions_total": 2,
                "sessions": [
                    {"actor": "claude:aaa", "commands": 3, "last_at": 4.0},
                    {"actor": "codex:bbb", "commands": 1, "last_at": 2.0},
                ],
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
        main = {"actor": f"codex:{MAIN[:12]}", "commands": 2, "last_at": 2.0}
        other = {"actor": "codex:unknown-tag", "commands": 1, "last_at": 0.5}
        self.assertEqual(
            self.report(), {"sessions_total": 2, "sessions": [main, other]}
        )

    def test_lists_the_last_twenty_and_counts_them_all(self) -> None:
        self.logs([], [line(f"codex:s{n}", float(n)) for n in range(1, 24)])
        found = self.report()
        self.assertEqual(found["sessions_total"], 23)
        self.assertEqual(
            [s["actor"] for s in found["sessions"]],
            [f"codex:s{n}" for n in range(23, 3, -1)],
        )

    def test_no_ai_commands_gives_an_empty_report(self) -> None:
        self.logs([], [line("user", 1.0)])
        self.assertEqual(self.report(), {"sessions_total": 0, "sessions": []})

    def test_real_commands_of_two_sessions_and_a_person(self) -> None:
        claude = {"CLAUDE_CODE_SESSION_ID": "aaaaaaaa-0000-1111"}
        codex = {"CODEX_THREAD_ID": "bbbbbbbb-0000-2222"}
        for env in (claude, claude, codex, {}):
            self.muninn("sessions", env=env)
        found = self.report()
        self.assertEqual(found["sessions_total"], 2)
        self.assertEqual(
            {s["actor"]: s["commands"] for s in found["sessions"]},
            {"claude:aaaaaaaa-000": 2, "codex:bbbbbbbb-000": 1},
        )
        log = (self.home / "calls.jsonl").read_text()
        self.assertNotIn("learning", log)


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
        self.assertEqual(
            out["ai_commands"], {"sessions_total": 0, "sessions": []}
        )
        self.assertGreaterEqual(
            out["retrieval_outcomes"]["search"]["calls"], 1
        )

    def test_claude_learning_run_is_marked(self) -> None:
        self.check_run_is_marked("claude", "CLAUDE_CODE_SESSION_ID")

    def test_codex_learning_run_is_marked(self) -> None:
        self.check_run_is_marked("codex", "CODEX_THREAD_ID")
