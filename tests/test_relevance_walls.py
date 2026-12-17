"""The freeze record in the live tool and the salt in the measure."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from functools import cache
from pathlib import Path
from typing import Any

from tests.relevance_support import Q2, Q3, Q4, SESSIONS, make_scenario
from tests.test_relevance_live import write_fake
from tests.test_relevance_measure import ROOT, base_env, run_measure
from tools.relevance_metrics import split_of

DATE = "2026-11-08"
PROMPTS = {session[0]: session[4] for session in SESSIONS}
LATER = sorted(session[4] for session in SESSIONS if session[1][:10] > DATE)
# The day and the prompt of each session of the hash dev part.
DEV = [
    (session[1][:10], session[4])
    for session in SESSIONS
    if split_of("claude", session[0]) == "dev"
]
# The day before the last dev session, so the date removes one or more.
CUT = str(date.fromisoformat(max(d for d, _ in DEV)) - timedelta(days=1))
KEPT = sorted(prompt for day, prompt in DEV if day <= CUT)
# One salt puts a session with only later targets first. The other puts a
# session with an earlier target first.
PICKS = (("later", Q2), ("reachable", Q3))


def salt_for(first: str) -> str:
    """Return a salt that sorts one labelled holdout session first.

    Args:
        first: The session ID that must come first.

    Returns:
        The salt.
    """

    def head(salt: str) -> str:
        return min(
            (Q2, Q3, Q4),
            key=lambda x: hashlib.sha256(
                f"{salt}claude:{x}:1.1".encode()
            ).hexdigest(),
        )

    return next(f"s{n}" for n in range(1000) if head(f"s{n}") == first)


def record(raw: Path, name: str, salt: str, day: str = DATE) -> str:
    """Write one freeze record.

    Args:
        raw: The folder of the synthetic setting.
        name: The name of the record.
        salt: The salt of the record.
        day: The date of the record.

    Returns:
        The path of the file.
    """
    path = raw / f"{name}.json"
    body = {"commit": "abc1234", "date": day, "salt": salt}
    path.write_text(json.dumps(body))
    return str(path)


def live(
    raw: Path, name: str, args: tuple[str, ...]
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run the live tool with a fake ``claude`` command.

    Args:
        raw: The folder of the synthetic setting.
        name: The name of the run.
        args: The arguments of the run.

    Returns:
        The process and the sorted prompts that the sessions got.
    """
    log = raw / f"{name}.jsonl"
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "tools.relevance_live",
            *args,
            "--claude-bin",
            str(write_fake(raw)),
        ],
        cwd=ROOT,
        env=base_env(raw) | {"FAKE_CLAUDE_LOG": str(log)},
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    lines = log.read_text().splitlines() if log.exists() else []
    return done, sorted(json.loads(line)["stdin"] for line in lines)


@cache
def runs() -> dict[str, Any]:
    """Run the two tools on the splits of the scenario.

    Returns:
        The results of each run.
    """
    with tempfile.TemporaryDirectory() as text:
        raw = Path(text)
        home, roots = make_scenario(raw)
        store = ("--home", str(home), "--roots", roots)
        held = (*store, "--split", "holdout")
        whole = (*held, "--freeze", record(raw, "whole", "synthetic"))
        cut = record(raw, "cut", "synthetic", CUT)
        dev = (*store, "--split", "dev", "--freeze", cut)
        found: dict[str, Any] = {
            "live": live(raw, "all", whole),
            "live_dev": live(raw, "dev", dev),
        }
        for name, ident in PICKS:
            path = record(raw, name, salt_for(ident))
            one = (*held, "--freeze", path, "--limit", "1")
            found[name] = run_measure(raw, *one)
            found[f"live_{name}"] = live(raw, name, one)
        return found


class LiveFreezeTests(unittest.TestCase):
    """The live tool obeys the date and the salt of the record."""

    def test_live_holdout_starts_after_the_date(self) -> None:
        done, prompts = runs()["live"]
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(prompts, LATER)

    def test_live_dev_leaves_the_later_sessions_out(self) -> None:
        done, prompts = runs()["live_dev"]
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(prompts, KEPT)

    def test_live_sample_follows_the_salt(self) -> None:
        for name, ident in PICKS:
            done, prompts = runs()[f"live_{name}"]
            with self.subTest(salt=name):
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(prompts, [PROMPTS[ident]])


class MeasureSaltTests(unittest.TestCase):
    """The salt of the record chooses the sample of the measure."""

    def test_measure_sample_follows_the_salt(self) -> None:
        for name, want in (("later", (0, 1)), ("reachable", (1, 0))):
            done: subprocess.CompletedProcess[str] = runs()[name]
            with self.subTest(salt=name):
                self.assertEqual(done.returncode, 0, done.stderr)
                claude = json.loads(done.stdout)["claude"]
                part = claude["auto_recall_rare"]["other"]
                got = (part["cases"], part["unreachable"])
                self.assertEqual(got, want)


if __name__ == "__main__":
    unittest.main()
