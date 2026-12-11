"""The holdout by date and the salt."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from functools import cache
from pathlib import Path
from typing import Any

from tests.relevance_support import SESSIONS, make_scenario
from tests.test_relevance_measure import ROOT, base_env, run_measure
from tools.relevance_context import labelled_first, sample
from tools.relevance_metrics import split_of

DATE = "2026-11-08"
RECORD = {"commit": "abc1234", "date": DATE, "salt": "synthetic"}
BAD_RECORDS = (
    "not json",
    json.dumps({"commit": "abc1234", "date": DATE}),
    json.dumps({"commit": "abc1234", "date": "soon", "salt": "s"}),
)


def dev_count(last_day: str) -> int:
    """Count the scenario sessions of the hash dev part up to a day.

    Args:
        last_day: The last day that counts.

    Returns:
        The count of sessions.
    """
    return sum(
        split_of("claude", session[0]) == "dev" and session[1][:10] <= last_day
        for session in SESSIONS
    )


def population(out: dict[str, Any]) -> int:
    """Return the first-prompt population of the Claude provider.

    Args:
        out: The output of a run.

    Returns:
        The sum of the two groups.
    """
    part = out["claude"]["auto_recall_rare"]
    return part["other"]["population"] + part["template"]["population"]


@cache
def runs() -> dict[str, Any]:
    """Run each split on the scenario, and each bad input.

    Returns:
        The finished processes.
    """
    with tempfile.TemporaryDirectory() as text:
        raw = Path(text)
        home, roots = make_scenario(raw)
        args = ("--home", str(home), "--roots", roots)
        record = raw / "freeze.json"
        record.write_text(json.dumps(RECORD))
        freeze = ("--freeze", str(record))
        held = (*args, "--split", "holdout")
        skip = raw / "skip.txt"
        skip.write_text(f"{SESSIONS[-1][0]}\n")
        extra = (*held, *freeze, "--owner", "--exclude-sessions", str(skip))
        bad = []
        for index, body in enumerate(BAD_RECORDS):
            path = raw / f"bad{index}.json"
            path.write_text(body)
            bad.append(run_measure(raw, *args, "--freeze", str(path)))
        absent = str(raw / "absent")
        bad.append(run_measure(raw, *args, "--freeze", absent))
        bad.append(run_measure(raw, *args, "--exclude-sessions", absent))
        bad.append(run_measure(raw, *held))
        live = subprocess.run(
            [
                sys.executable,
                "-m",
                "tools.relevance_live",
                *held,
                "--claude-bin",
                absent,
            ],
            cwd=ROOT,
            env=base_env(raw),
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        return {
            "holdout": run_measure(raw, *held, *freeze),
            "dev": run_measure(raw, *args, "--split", "dev", *freeze),
            "plain_dev": run_measure(raw, *args, "--split", "dev"),
            "direct": run_measure(raw, *extra),
            "source": run_measure(raw, "--source", str(ROOT), *extra),
            "bad": [*bad, live],
        }


class SplitCase(unittest.TestCase):
    """Read the output of one split run."""

    def out(self, name: str) -> dict[str, Any]:
        """Return the output of a run that ended well.

        Args:
            name: The name of the run.

        Returns:
            The JSON object.
        """
        done = runs()[name]
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)


class FreezeTests(SplitCase):
    """The holdout holds the sessions after the date of the record."""

    def test_holdout_starts_after_the_date(self) -> None:
        out = self.out("holdout")
        self.assertEqual(population(out), 4)
        self.assertEqual(out["meta"]["split"], "holdout")
        self.assertEqual(
            out["meta"]["freeze"], {"commit": "abc1234", "date": DATE}
        )

    def test_dev_leaves_the_later_sessions_out(self) -> None:
        self.assertEqual(population(self.out("dev")), dev_count(DATE))

    def test_dev_with_no_record_is_the_hash_part(self) -> None:
        out = self.out("plain_dev")
        self.assertIsNone(out["meta"]["freeze"])
        self.assertEqual(population(out), dev_count("2026-12-31"))

    def test_source_run_gets_each_option(self) -> None:
        out = self.out("direct")
        self.assertEqual(population(out), 3)
        self.assertEqual(runs()["source"].stdout, runs()["direct"].stdout)

    def test_bad_inputs_exit_two_with_no_stdout(self) -> None:
        for index, done in enumerate(runs()["bad"]):
            with self.subTest(case=index):
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertEqual(done.stdout, "")
                self.assertNotEqual(done.stderr.strip(), "")


class SaltTests(unittest.TestCase):
    """The salt changes the order of a sample."""

    def test_sample_hashes_the_salt_and_the_ref(self) -> None:
        items = [f"ref{n}" for n in range(20)]
        want = sorted(
            items,
            key=lambda x: hashlib.sha256(f"pepper{x}".encode()).hexdigest(),
        )
        got = sample(items, lambda x: x, 5, salt="pepper")
        self.assertEqual(got, want[:5])
        first = labelled_first(
            items, lambda x: x, lambda _: False, 5, salt="pepper"
        )
        self.assertEqual(first, want[:5])


if __name__ == "__main__":
    unittest.main()
