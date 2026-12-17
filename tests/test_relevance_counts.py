"""The relevance measure: sample sizes, labels and counts per section."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import unittest
from functools import cache
from pathlib import Path
from typing import Any

from tests.test_relevance_measure import (
    FIELDS,
    FIXTURE,
    PROVIDERS,
    RANKED,
    UNRATED,
    fixture_runs,
    parsed,
    recall_parts,
    run_measure,
)
from tools.relevance import DEFAULT_LIMIT

# The task shows that ``--limit 10`` ended in 7 minutes before any fix.
LIMIT_FLOOR = 10
# The default of the tool before this change.
LIMIT_BEFORE = 200
START_CMD = "hook session-start"
ROOT_OF = {"claude": "claude-projects", "codex": "codex-sessions"}
SEARCHES = ("known_text_search_prompt", "known_text_search_reply")
SAMPLED = (*SEARCHES, "opened_after_search")
AUTO = ("auto_recall_full", "auto_recall_rare")
RATED = ("rating_full", "rating_rare")
UNRATED_PARTS = UNRATED[1:5]
CLAUDE_FOLDER = "claude-projects/-nonexistent-muninn-fixture-alpha"


class SampleTests(unittest.TestCase):
    """Each sampled section gives its sample and its population."""

    def test_default_limit_is_a_positive_constant(self) -> None:
        self.assertIsInstance(DEFAULT_LIMIT, int)
        self.assertGreaterEqual(DEFAULT_LIMIT, LIMIT_FLOOR)
        out = parsed(fixture_runs()["first"])
        self.assertEqual(out["meta"]["limit"], DEFAULT_LIMIT)

    def test_output_says_if_the_default_is_smaller(self) -> None:
        for name in ("first", "one"):
            meta = parsed(fixture_runs()[name])["meta"]
            with self.subTest(run=name):
                self.assertEqual(meta["default_limit"], DEFAULT_LIMIT)
                self.assertIs(
                    meta["default_limit_reduced"],
                    DEFAULT_LIMIT < LIMIT_BEFORE,
                )

    def test_sample_is_the_smaller_of_limit_and_population(self) -> None:
        runs = fixture_runs()
        for name in ("first", "small", "one", "dev", "holdout"):
            out = parsed(runs[name])
            limit = out["meta"]["limit"]
            for provider in PROVIDERS:
                for section in SAMPLED:
                    part = out[provider][section]
                    with self.subTest(
                        run=name, provider=provider, section=section
                    ):
                        self.assertEqual(
                            part["sample"],
                            min(limit, part["population"]),
                        )
                        self.assertEqual(
                            part["population"],
                            part["other_population"]
                            + part["template_population"],
                        )
                for key, part in recall_parts(out[provider]).items():
                    whole = (
                        "labelled_population"
                        if key[0] in RATED
                        else "population"
                    )
                    with self.subTest(run=name, provider=provider, part=key):
                        self.assertEqual(
                            part["sample"], min(limit, part[whole])
                        )

    def test_ranked_cases_are_the_sample(self) -> None:
        runs = fixture_runs()
        for name in ("first", "small", "one"):
            out = parsed(runs[name])
            for provider in PROVIDERS:
                for section in SAMPLED:
                    part = out[provider][section]
                    with self.subTest(
                        run=name, provider=provider, section=section
                    ):
                        self.assertEqual(part["cases"], part["sample"])

    def test_recall_sample_is_the_sum_of_its_cases(self) -> None:
        runs = fixture_runs()
        for name in ("first", "small", "one"):
            out = parsed(runs[name])
            for provider in PROVIDERS:
                for key, part in recall_parts(out[provider]).items():
                    with self.subTest(run=name, provider=provider, part=key):
                        self.assertEqual(
                            part["sample"],
                            part["cases"]
                            + part["unreachable"]
                            + part["unlabelled"],
                        )
                        self.assertLessEqual(
                            part["labelled_population"], part["population"]
                        )

    def test_limit_one_takes_a_labelled_session_first(self) -> None:
        out = parsed(fixture_runs()["one"])
        self.assertEqual(out["meta"]["limit"], 1)
        for provider in PROVIDERS:
            for section in AUTO:
                part = out[provider][section]["other"]
                with self.subTest(provider=provider, section=section):
                    self.assertEqual(part["sample"], 1)
                    self.assertEqual(part["cases"], 1)
                    self.assertEqual(part["unlabelled"], 0)

    def test_limit_does_not_change_the_population(self) -> None:
        runs = fixture_runs()
        whole = parsed(runs["first"])
        one = parsed(runs["one"])
        for provider in PROVIDERS:
            for section in SAMPLED:
                with self.subTest(provider=provider, section=section):
                    self.assertEqual(
                        one[provider][section]["population"],
                        whole[provider][section]["population"],
                    )


class SectionCountTests(unittest.TestCase):
    """The counts of each section fit together."""

    def test_known_items_have_enough_cases(self) -> None:
        out = parsed(fixture_runs()["first"])
        for provider in PROVIDERS:
            for section in SEARCHES:
                part = out[provider][section]
                with self.subTest(provider=provider, section=section):
                    self.assertGreaterEqual(part["cases"], 6)
                    self.assertGreaterEqual(part["found_at_10"], 1)

    def test_each_provider_has_an_opened_pair(self) -> None:
        out = parsed(fixture_runs()["first"])
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                part = out[provider]["opened_after_search"]
                self.assertGreaterEqual(part["cases"], 1)

    def test_found_counts_grow_with_k(self) -> None:
        out = parsed(fixture_runs()["first"])
        for provider in PROVIDERS:
            for section, fields in FIELDS.items():
                if fields is not RANKED:
                    continue
                part = out[provider][section]
                with self.subTest(provider=provider, section=section):
                    self.assertLessEqual(
                        part["found_at_1"], part["found_at_3"]
                    )
                    self.assertLessEqual(
                        part["found_at_3"], part["found_at_10"]
                    )
                    self.assertLessEqual(part["found_at_10"], part["cases"])

    def test_recall_counts_add_up(self) -> None:
        out = parsed(fixture_runs()["first"])
        for provider in PROVIDERS:
            for key, part in recall_parts(out[provider]).items():
                hits = part["top1_relevant"] + part["top1_noise"]
                with self.subTest(provider=provider, part=key):
                    self.assertEqual(hits + part["silent"], part["cases"])
                    self.assertLessEqual(part["no_data"], part["unlabelled"])

    def test_unrated_parts_add_up_to_items(self) -> None:
        runs = fixture_runs()
        for name in ("first", "dev", "holdout"):
            out = parsed(runs[name])
            for provider in PROVIDERS:
                part = out[provider]["unrated"]
                total = sum(part[key] for key in UNRATED_PARTS)
                with self.subTest(run=name, provider=provider):
                    self.assertEqual(total, part["items"])


def fixture_labels() -> dict[str, dict[str, list[str]]]:
    """Return the labelled threads of the fixture, by provider.

    Returns:
        The ``opened`` and the ``rated`` thread IDs of each provider.
    """
    cases = json.loads((FIXTURE / "cases.json").read_text())
    return cases["labels"]


def transcript(provider: str, thread: str) -> Path:
    """Return the one fixture transcript of a thread.

    Args:
        provider: The provider name.
        thread: The thread ID.

    Returns:
        The path of the transcript.
    """
    found = sorted((FIXTURE / ROOT_OF[provider]).rglob(f"*{thread}.jsonl"))
    if len(found) != 1:
        raise AssertionError(f"no single transcript for {thread}")
    return found[0]


def start_lines() -> list[dict[str, Any]]:
    """Return the start-block lines of the fixture call log.

    Returns:
        The lines with the start command.
    """
    text = (FIXTURE / "calls.jsonl").read_text()
    lines = [json.loads(line) for line in text.splitlines() if line]
    return [line for line in lines if line.get("cmd") == START_CMD]


class RatedLabelTests(unittest.TestCase):
    """A rating label stays out of the automatic recall."""

    def test_each_provider_has_rated_sessions_apart(self) -> None:
        labels = fixture_labels()
        self.assertEqual(set(labels), set(PROVIDERS))
        for provider in PROVIDERS:
            part = labels[provider]
            with self.subTest(provider=provider):
                self.assertGreaterEqual(len(part["rated"]), 1)
                self.assertGreaterEqual(len(part["opened"]), 1)
                self.assertFalse(set(part["rated"]) & set(part["opened"]))

    def test_rated_sessions_open_nothing_and_rate_useful(self) -> None:
        useful = re.compile(r"Memory K_[0-9a-f]{32}:\s*useful")
        for provider, part in fixture_labels().items():
            for thread in part["rated"]:
                text = transcript(provider, thread).read_text()
                with self.subTest(provider=provider, thread=thread):
                    self.assertNotIn("muninn open", text)
                    self.assertRegex(text, useful)

    def test_rated_sessions_have_a_start_block_with_own_tag(self) -> None:
        actors = {str(line.get("actor")) for line in start_lines()}
        for provider, part in fixture_labels().items():
            others = sorted((FIXTURE / ROOT_OF[provider]).rglob("*.jsonl"))
            for thread in part["rated"]:
                tag = re.sub(r"[^\w-]", "", thread)[:12]
                with self.subTest(provider=provider, thread=thread):
                    self.assertIn(f"{provider}:{tag}", actors)
                    named = [p for p in others if tag in p.name]
                    self.assertEqual(len(named), 1)

    def test_each_label_type_has_its_own_section(self) -> None:
        out = parsed(fixture_runs()["first"])
        for provider, part in fixture_labels().items():
            parts = recall_parts(out[provider])
            wanted = {
                "auto_recall_full": len(part["opened"]),
                "auto_recall_rare": len(part["opened"]),
                "rating_full": len(part["rated"]),
                "rating_rare": len(part["rated"]),
            }
            for name, count in wanted.items():
                found = parts[name, "other"]
                with self.subTest(provider=provider, section=name):
                    self.assertEqual(found["labelled_population"], count)
                    self.assertEqual(found["cases"], count)

    def test_each_labelled_top_hit_is_related(self) -> None:
        out = parsed(fixture_runs()["first"])
        for provider, part in fixture_labels().items():
            parts = recall_parts(out[provider])
            wanted = {
                "auto_recall_rare": len(part["opened"]),
                "rating_rare": len(part["rated"]),
            }
            for name, count in wanted.items():
                found = parts[name, "other"]
                with self.subTest(provider=provider, section=name):
                    self.assertEqual(found["top1_relevant"], count)
                    self.assertEqual(found["top1_noise"], 0)
                    self.assertEqual(found["risk"], 0)
                    self.assertEqual(found["coverage"], 1)

    def test_start_ratings_count_the_useful_items(self) -> None:
        out = parsed(fixture_runs()["first"])
        for provider, part in fixture_labels().items():
            found = out[provider]["start_ratings"]
            with self.subTest(provider=provider):
                self.assertGreaterEqual(found["sessions"], len(part["rated"]))
                self.assertGreaterEqual(found["useful"], len(part["rated"]))
                self.assertEqual(found["other_sessions"], found["sessions"])


def change(folder: Path, name: str, old: str, new: str) -> None:
    """Replace a text in one file of a fixture copy.

    Args:
        folder: The fixture copy.
        name: The end of the file name, before ``.jsonl``.
        old: The text to replace.
        new: The new text.
    """
    path = next(folder.rglob(f"*{name}.jsonl"))
    text = path.read_text()
    if old not in text:
        raise AssertionError(f"{name} has no {old}")
    path.write_text(text.replace(old, new))


@cache
def changed_runs() -> dict[str, Any]:
    """Run the measure on a changed copy of the fixture.

    One rated session starts before the session that its item cites. Some
    sessions get a different entrypoint.

    Returns:
        The finished processes with and without ``--owner``.
    """
    with tempfile.TemporaryDirectory() as text:
        raw = Path(text)
        copy = raw / "fixture"
        shutil.copytree(FIXTURE, copy)
        change(copy, "00000000c004", "2026-11-16T", "2026-11-09T")
        cli = '"entrypoint":"cli"'
        change(copy, "00000000c003", cli, '"entrypoint":"sdk-cli"')
        change(copy, "00000000c004", cli, '"entrypoint":"desktop"')
        old = '"originator":"codex_cli_rs"'
        source = '"source":"cli"'
        change(copy, "00000000d003", old, '"originator":"codex_exec"')
        change(copy, "00000000d003", source, '"source":"exec"')
        change(copy, "00000000d004", source, '"source":"vscode"')
        args = ("--fixture", str(copy))
        return {
            "plain": run_measure(raw, *args),
            "owner": run_measure(raw, *args, "--owner"),
        }


class ChangedFixtureTests(unittest.TestCase):
    """Later targets of ratings and the owner filter of each provider."""

    def out(self, name: str) -> dict[str, Any]:
        """Return the output of a run that ended well.

        Args:
            name: The name of the run.

        Returns:
            The JSON object.
        """
        done = changed_runs()[name]
        self.assertEqual(done.returncode, 0, done.stderr)
        return parsed(done)

    def test_later_rating_target_is_unreachable(self) -> None:
        part = self.out("plain")["claude"]["rating_labels"]["rare"]["other"]
        self.assertEqual(part["labelled_population"], 1)
        self.assertEqual(part["unreachable"], 1)
        self.assertEqual(part["cases"], 0)
        self.assertIsNone(part["risk"])
        self.assertIsNone(part["coverage"])

    def test_owner_keeps_the_sessions_of_a_person(self) -> None:
        # Claude keeps ``cli`` and ``desktop``. Codex keeps only ``cli``.
        for provider, want in (("claude", [4, 3]), ("codex", [4, 2])):
            counts = [
                self.out(name)[provider]["auto_recall_rare"]["other"][
                    "population"
                ]
                for name in ("plain", "owner")
            ]
            with self.subTest(provider=provider):
                self.assertEqual(counts, want)


if __name__ == "__main__":
    unittest.main()
