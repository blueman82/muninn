"""The relevance measure: sample sizes, labels and counts per section."""

from __future__ import annotations

import json
import re
import unittest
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
)
from tools.relevance import DEFAULT_LIMIT

# The task shows that ``--limit 10`` ended in 7 minutes before any fix.
LIMIT_FLOOR = 10
START_CMD = "hook session-start"
ROOT_OF = {"claude": "claude-projects", "codex": "codex-sessions"}
SAMPLED = (
    "known_prompt",
    "known_reply",
    "opened_after_search",
    "auto_recall_full",
    "auto_recall_rare",
)
AUTO = ("auto_recall_full", "auto_recall_rare")
UNRATED_PARTS = UNRATED[1:6]


class SampleTests(unittest.TestCase):
    """Each sampled section gives its sample and its population."""

    def test_default_limit_is_a_positive_constant(self) -> None:
        self.assertIsInstance(DEFAULT_LIMIT, int)
        self.assertGreaterEqual(DEFAULT_LIMIT, LIMIT_FLOOR)
        out = parsed(fixture_runs()["first"])
        self.assertEqual(out["meta"]["limit"], DEFAULT_LIMIT)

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

    def test_ranked_cases_are_the_sample(self) -> None:
        runs = fixture_runs()
        for name in ("first", "small", "one"):
            out = parsed(runs[name])
            for provider in PROVIDERS:
                for section in SAMPLED:
                    if section in AUTO:
                        continue
                    part = out[provider][section]
                    with self.subTest(
                        run=name, provider=provider, section=section
                    ):
                        self.assertEqual(part["cases"], part["sample"])

    def test_recall_sample_is_cases_and_unlabelled(self) -> None:
        runs = fixture_runs()
        for name in ("first", "small", "one"):
            out = parsed(runs[name])
            for provider in PROVIDERS:
                for section in AUTO:
                    part = out[provider][section]
                    with self.subTest(
                        run=name, provider=provider, section=section
                    ):
                        self.assertEqual(
                            part["sample"],
                            part["cases"] + part["unlabelled"],
                        )
                        self.assertLessEqual(
                            part["labelled_population"],
                            part["population"],
                        )
                        self.assertGreaterEqual(
                            part["labelled_population"], part["cases"]
                        )

    def test_fixture_has_a_labelled_session_for_each_provider(self) -> None:
        out = parsed(fixture_runs()["first"])
        for provider in PROVIDERS:
            for section in AUTO:
                part = out[provider][section]
                with self.subTest(provider=provider, section=section):
                    self.assertGreaterEqual(part["labelled_population"], 1)
                    self.assertGreater(part["population"], 1)

    def test_limit_one_takes_a_labelled_session_first(self) -> None:
        out = parsed(fixture_runs()["one"])
        self.assertEqual(out["meta"]["limit"], 1)
        for provider in PROVIDERS:
            for section in AUTO:
                part = out[provider][section]
                with self.subTest(provider=provider, section=section):
                    self.assertEqual(part["sample"], 1)
                    self.assertEqual(part["cases"], 1)
                    self.assertEqual(part["unlabelled"], 0)

    def test_split_populations_add_up_to_all(self) -> None:
        runs = fixture_runs()
        whole = parsed(runs["first"])
        dev = parsed(runs["dev"])
        held = parsed(runs["holdout"])
        for provider in PROVIDERS:
            for section in SAMPLED:
                with self.subTest(provider=provider, section=section):
                    self.assertEqual(
                        dev[provider][section]["population"]
                        + held[provider][section]["population"],
                        whole[provider][section]["population"],
                    )

    def test_split_labelled_populations_add_up_to_all(self) -> None:
        runs = fixture_runs()
        whole = parsed(runs["first"])
        dev = parsed(runs["dev"])
        held = parsed(runs["holdout"])
        for provider in PROVIDERS:
            for section in AUTO:
                with self.subTest(provider=provider, section=section):
                    self.assertEqual(
                        dev[provider][section]["labelled_population"]
                        + held[provider][section]["labelled_population"],
                        whole[provider][section]["labelled_population"],
                    )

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

    def test_limit_caps_each_sample(self) -> None:
        out = parsed(fixture_runs()["small"])
        self.assertEqual(out["meta"]["limit"], 2)
        for provider in PROVIDERS:
            for section in ("known_prompt", "known_reply"):
                with self.subTest(provider=provider, section=section):
                    self.assertLessEqual(out[provider][section]["cases"], 2)


class SectionCountTests(unittest.TestCase):
    """The counts of each section fit together."""

    def test_recall_rare_has_a_relevant_top_hit(self) -> None:
        out = parsed(fixture_runs()["first"])
        for provider in PROVIDERS:
            part = out[provider]["auto_recall_rare"]
            with self.subTest(provider=provider):
                self.assertGreaterEqual(part["top1_relevant"], 1)

    def test_known_items_have_enough_cases(self) -> None:
        out = parsed(fixture_runs()["first"])
        for provider in PROVIDERS:
            for section in ("known_prompt", "known_reply"):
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
            for section in AUTO:
                part = out[provider][section]
                hits = part["top1_relevant"] + part["top1_noise"]
                with self.subTest(provider=provider, section=section):
                    self.assertEqual(hits + part["silent"], part["cases"])
                    self.assertEqual(
                        part["failures"],
                        part["top1_noise"] + part["silent"],
                    )
                    self.assertLessEqual(
                        part["unverified_hits"], part["unlabelled"]
                    )

    def test_unrated_parts_add_up_to_items(self) -> None:
        runs = fixture_runs()
        for name in ("first", "dev", "holdout"):
            out = parsed(runs[name])
            for provider in PROVIDERS:
                part = out[provider]["unrated"]
                total = sum(part[key] for key in UNRATED_PARTS)
                with self.subTest(run=name, provider=provider):
                    self.assertEqual(total, part["items"])

    def test_splits_add_up_to_all(self) -> None:
        runs = fixture_runs()
        whole = parsed(runs["first"])
        dev = parsed(runs["dev"])
        held = parsed(runs["holdout"])
        self.assertEqual(dev["meta"]["split"], "dev")
        self.assertEqual(held["meta"]["split"], "holdout")
        for provider in PROVIDERS:
            for section in ("known_prompt", "known_reply"):
                with self.subTest(provider=provider, section=section):
                    self.assertEqual(
                        dev[provider][section]["cases"]
                        + held[provider][section]["cases"],
                        whole[provider][section]["cases"],
                    )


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
    """A useful rating gives a label to the recall trial."""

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

    def test_labelled_population_counts_both_labels(self) -> None:
        out = parsed(fixture_runs()["first"])
        for provider, part in fixture_labels().items():
            count = len(part["opened"]) + len(part["rated"])
            for section in AUTO:
                found = out[provider][section]
                with self.subTest(provider=provider, section=section):
                    self.assertEqual(found["labelled_population"], count)
                    self.assertEqual(found["cases"], count)

    def test_each_labelled_top_hit_is_related(self) -> None:
        out = parsed(fixture_runs()["first"])
        for provider, part in fixture_labels().items():
            count = len(part["opened"]) + len(part["rated"])
            found = out[provider]["auto_recall_rare"]
            with self.subTest(provider=provider):
                self.assertEqual(found["top1_relevant"], count)
                self.assertEqual(found["top1_noise"], 0)

    def test_start_ratings_count_the_useful_items(self) -> None:
        out = parsed(fixture_runs()["first"])
        for provider, part in fixture_labels().items():
            found = out[provider]["start_ratings"]
            with self.subTest(provider=provider):
                self.assertGreaterEqual(found["sessions"], len(part["rated"]))
                self.assertGreaterEqual(found["useful"], len(part["rated"]))


if __name__ == "__main__":
    unittest.main()
