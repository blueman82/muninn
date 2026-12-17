"""The relevance measure in home mode reads a store and changes nothing."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from functools import cache
from pathlib import Path
from typing import Any

from tests.test_relevance_measure import (
    CANARY,
    FIELDS,
    FREEZE,
    PROVIDERS,
    digests,
    make_home,
    run_measure,
)

LOST_ITEM = "K_" + "7" * 32
# A start block of a session that the store does not have.
LOST_BLOCK = {
    "actor": "claude:zzzzunknown0",
    "at": 1796100000.0,
    "cmd": "hook session-start",
    "knowledge_ids": [LOST_ITEM],
}


@cache
def home_runs() -> dict[str, Any]:
    """Run the measure two times in home mode on an ingested store.

    The call log of the store gets one start block of a lost session.

    Returns:
        The processes and the digests before and after the runs.
    """
    with tempfile.TemporaryDirectory() as text:
        raw = Path(text)
        home, roots = make_home(raw)
        with (home / "calls.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(LOST_BLOCK) + "\n")
        record = raw / "freeze.json"
        record.write_text(json.dumps(FREEZE))
        before = digests(raw / "store") | digests(raw / "roots")
        args = ("--home", str(home), "--roots", roots)
        first = run_measure(raw, *args)
        second = run_measure(raw, *args)
        held = run_measure(
            raw, *args, "--split", "holdout", "--freeze", str(record)
        )
        return {
            "first": first,
            "second": second,
            "holdout": held,
            "before": before,
            "after": digests(raw / "store") | digests(raw / "roots"),
            "tmp_last": sorted(p.name for p in (raw / "tmp").iterdir()),
        }


class HomeModeTests(unittest.TestCase):
    """The measure on a data folder reads it and changes nothing."""

    def assert_ran(self, done: subprocess.CompletedProcess[str]) -> None:
        """Assert that one run ended well with one JSON line.

        Args:
            done: The finished process.
        """
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip().count("\n"), 0)
        self.assertIsInstance(json.loads(done.stdout), dict)

    def test_home_mode_exits_zero_with_home_meta(self) -> None:
        done: subprocess.CompletedProcess[str] = home_runs()["first"]
        self.assert_ran(done)
        out = json.loads(done.stdout)
        self.assertEqual(out["meta"]["mode"], "home")
        self.assertEqual(out["knowledge_in"]["cases"], 0)
        for provider in PROVIDERS:
            self.assertEqual(set(out[provider]), set(FIELDS))

    def test_two_home_runs_print_the_same_bytes(self) -> None:
        runs = home_runs()
        self.assert_ran(runs["first"])
        self.assertEqual(runs["first"].stdout, runs["second"].stdout)

    def test_store_and_transcripts_stay_the_same(self) -> None:
        runs = home_runs()
        self.assert_ran(runs["first"])
        self.assertGreater(len(runs["before"]), 0)
        self.assertEqual(runs["before"], runs["after"])

    def test_home_run_removes_its_temp_folder(self) -> None:
        runs = home_runs()
        self.assert_ran(runs["first"])
        self.assertEqual(runs["tmp_last"], [])

    def test_home_output_holds_no_transcript_text(self) -> None:
        runs = home_runs()
        for name in ("first", "second"):
            done: subprocess.CompletedProcess[str] = runs[name]
            with self.subTest(run=name):
                self.assert_ran(done)
                self.assertNotIn(CANARY, done.stdout + done.stderr)

    def test_lost_session_is_unresolved_not_unassessed(self) -> None:
        done: subprocess.CompletedProcess[str] = home_runs()["first"]
        self.assert_ran(done)
        out = json.loads(done.stdout)
        unrated = out["claude"]["unrated"]
        self.assertEqual(unrated["items"], 1)
        self.assertEqual(unrated["unresolved"], 1)
        self.assertEqual(out["claude"]["start_ratings"]["unassessed"], 0)
        self.assertEqual(out["codex"]["unrated"]["items"], 0)
        self.assertNotIn(LOST_ITEM, done.stdout)
        self.assertNotIn("zzzzunknown0", done.stdout)

    def test_holdout_leaves_the_lost_session_out(self) -> None:
        done: subprocess.CompletedProcess[str] = home_runs()["holdout"]
        self.assert_ran(done)
        out = json.loads(done.stdout)
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                part = out[provider]["unrated"]
                self.assertEqual(part["unresolved"], 0)

    def test_missing_store_exits_two_with_no_stdout(self) -> None:
        with tempfile.TemporaryDirectory() as text:
            raw = Path(text)
            empty = raw / "empty"
            empty.mkdir()
            done = run_measure(raw, "--home", str(empty))
        self.assertEqual(done.returncode, 2)
        self.assertEqual(done.stdout, "")
        self.assertNotEqual(done.stderr.strip(), "")


if __name__ == "__main__":
    unittest.main()
