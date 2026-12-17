"""Template groups, later targets, owner filters and the rating cut."""

from __future__ import annotations

import json
import tempfile
import unittest
from functools import cache
from pathlib import Path
from typing import Any

from tests.relevance_support import (
    Q1,
    WALRUS,
    T,
    make_scenario,
    make_sibling_store,
)
from tests.test_relevance_measure import CANARY, digests, run_measure

METHODS = ("auto_recall_full", "auto_recall_rare")


@cache
def runs() -> dict[str, Any]:
    """Run the measure on the scenario with each filter.

    Returns:
        The finished processes and the digests before and after.
    """
    with tempfile.TemporaryDirectory() as text:
        raw = Path(text)
        home, roots = make_scenario(raw)
        skip = raw / "skip.txt"
        skip.write_text(f"{Q1}\n\n{T[4]}\n")
        args = ("--home", str(home), "--roots", roots)
        before = digests(home) | digests(raw / "scn")
        return {
            "plain": run_measure(raw, *args),
            "owner": run_measure(raw, *args, "--owner"),
            "skip": run_measure(raw, *args, "--exclude-sessions", str(skip)),
            "before": before,
            "after": digests(home) | digests(raw / "scn"),
        }


class ScenarioCase(unittest.TestCase):
    """Read the output of one scenario run."""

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

    def assert_fields(
        self, part: dict[str, Any], want: dict[str, Any]
    ) -> None:
        """Assert the named fields of a section.

        Args:
            part: The section.
            want: The expected values.
        """
        self.assertEqual({key: part[key] for key in want}, want)


class LabelledRecallTests(ScenarioCase):
    """Later targets are unreachable and silence is no error."""

    def test_other_sessions_give_risk_and_coverage(self) -> None:
        for method in METHODS:
            part = self.out("plain")["claude"][method]["other"]
            with self.subTest(method=method):
                self.assert_fields(
                    part,
                    {
                        "cases": 3,
                        "unreachable": 1,
                        "top1_relevant": 2,
                        "top1_noise": 0,
                        "silent": 1,
                        "risk": 0,
                        "risk_upper": 0.776,
                        "coverage": 0.667,
                        "coverage_lower": 0.135,
                        "labelled_population": 4,
                        "population": 13,
                        "sample": 13,
                        "echo": 0,
                    },
                )
                self.assertEqual(
                    part["sample"],
                    part["cases"] + part["unreachable"] + part["unlabelled"],
                )
                self.assertNotIn("failures", part)


class TemplateTests(ScenarioCase):
    """Template runs stand apart and their sibling hits are echoes."""

    def test_template_part_counts_echoes_and_no_data(self) -> None:
        for method in METHODS:
            part = self.out("plain")["claude"][method]["template"]
            with self.subTest(method=method):
                self.assert_fields(
                    part,
                    {
                        "population": 5,
                        "sample": 5,
                        "cases": 0,
                        "unlabelled": 5,
                        "labelled_population": 0,
                        "echo": 4,
                        "no_data": 4,
                        "risk": None,
                        "risk_upper": None,
                        "coverage": None,
                        "coverage_lower": None,
                    },
                )

    def test_sibling_hit_with_other_text_is_no_echo(self) -> None:
        with tempfile.TemporaryDirectory() as text:
            raw = Path(text)
            home, roots = make_sibling_store(raw)
            done = run_measure(raw, "--home", str(home), "--roots", roots)
        self.assertEqual(done.returncode, 0, done.stderr)
        claude = json.loads(done.stdout)["claude"]
        for method in METHODS:
            with self.subTest(method=method):
                self.assert_fields(
                    claude[method]["template"],
                    {"population": 5, "no_data": 1, "echo": 0},
                )

    def test_unreachable_session_counts_no_echo(self) -> None:
        with tempfile.TemporaryDirectory() as text:
            raw = Path(text)
            home, roots = make_scenario(raw, late_opener=True)
            done = run_measure(raw, "--home", str(home), "--roots", roots)
        self.assertEqual(done.returncode, 0, done.stderr)
        claude = json.loads(done.stdout)["claude"]
        for method in METHODS:
            with self.subTest(method=method):
                self.assert_fields(
                    claude[method]["template"],
                    {
                        "labelled_population": 1,
                        "unreachable": 1,
                        "cases": 0,
                        "unlabelled": 4,
                        "echo": 3,
                        "no_data": 3,
                    },
                )

    def test_population_numbers_stand_apart(self) -> None:
        claude = self.out("plain")["claude"]
        self.assert_fields(
            claude["known_text_search_prompt"],
            {
                "population": 18,
                "other_population": 13,
                "template_population": 5,
            },
        )
        self.assert_fields(
            claude["opened_after_search"],
            {
                "population": 5,
                "other_population": 5,
                "template_population": 0,
            },
        )
        self.assert_fields(
            claude["start_ratings"],
            {"sessions": 2, "other_sessions": 1, "template_sessions": 1},
        )


class FilterTests(ScenarioCase):
    """The owner filter and the exclude list remove cases."""

    def test_owner_keeps_sessions_that_a_person_started(self) -> None:
        out = self.out("owner")
        claude = out["claude"]
        self.assertIs(out["meta"]["owner"], True)
        recall = claude["auto_recall_rare"]
        self.assertEqual(recall["other"]["population"], 12)
        self.assertEqual(recall["template"]["population"], 0)
        search = claude["known_text_search_prompt"]
        self.assertEqual(search["population"], 12)
        self.assertEqual(claude["start_ratings"]["sessions"], 1)
        self.assertEqual(claude["unrated"]["unresolved"], 0)

    def test_owner_drops_a_session_with_no_transcript(self) -> None:
        with tempfile.TemporaryDirectory() as text:
            raw = Path(text)
            home, roots = make_scenario(raw)
            folder = Path(json.loads(roots)["claude-projects"])
            next(folder.rglob(f"{WALRUS}.jsonl")).unlink()
            args = ("--home", str(home), "--roots", roots)
            plain = run_measure(raw, *args)
            owner = run_measure(raw, *args, "--owner")
        for done, count in ((plain, 13), (owner, 11)):
            self.assertEqual(done.returncode, 0, done.stderr)
            claude = json.loads(done.stdout)["claude"]
            part = claude["auto_recall_rare"]["other"]
            self.assertEqual(part["population"], count)

    def test_exclude_list_removes_its_sessions(self) -> None:
        out = self.out("skip")
        claude = out["claude"]
        self.assertEqual(out["meta"]["excluded"], 2)
        recall = claude["auto_recall_rare"]
        self.assertEqual(recall["other"]["population"], 12)
        self.assertEqual(recall["other"]["labelled_population"], 3)
        # Four runs stay a template group, because groups count each run.
        self.assertEqual(recall["template"]["population"], 4)
        self.assertEqual(claude["opened_after_search"]["population"], 4)

    def test_plain_run_has_no_filter(self) -> None:
        meta = self.out("plain")["meta"]
        self.assertIs(meta["owner"], False)
        self.assertEqual(meta["excluded"], 0)


class RatingCutTests(ScenarioCase):
    """The limit of the start ratings does not cut without a note."""

    def test_cut_is_reported(self) -> None:
        out = self.out("plain")
        self.assertEqual(out["meta"]["start_sessions_limit"], 50)
        self.assertEqual(out["meta"]["start_sessions_cut"], 5)
        unrated = out["claude"]["unrated"]
        self.assertEqual(unrated["items"], 50)
        self.assertEqual(unrated["unresolved"], 48)
        self.assertEqual(unrated["before_request"], 2)


class PrivacyTests(ScenarioCase):
    """The runs read the data and print no text of it."""

    def test_runs_change_nothing_and_print_no_text(self) -> None:
        for name in ("plain", "owner", "skip"):
            with self.subTest(run=name):
                self.out(name)
                done = runs()[name]
                self.assertNotIn(CANARY, done.stdout + done.stderr)
                self.assertNotIn(Q1, done.stdout)
        self.assertEqual(runs()["before"], runs()["after"])


if __name__ == "__main__":
    unittest.main()
