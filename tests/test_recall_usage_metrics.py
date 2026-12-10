"""Live recall usage and start ratings in the exporter and the board."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import Any

from muninn import obs_metrics
from tests.monitoring_support import ExporterCase, value

ROOT = Path(__file__).resolve().parent.parent
BOARD = ROOT / "integrations/monitoring/dashboards/muninn.json"
CLAUDE = "claude:aaaabbbbcccc"
CODEX = "codex:ddddeeeeffff"
USAGE = "muninn_recall_usage_total"
PROMPTS = "muninn_recall_prompts_total"
RATINGS = "muninn_start_ratings"
NEW = (RATINGS, USAGE, PROMPTS)
STATES = {
    "useful": 3,
    "noise": 1,
    "uncertain": 2,
    "unassessed": 7,
}


def zero(found: float | None) -> bool:
    """Tell if a counter is absent or zero.

    Args:
        found: The value of a sample, or None.

    Returns:
        True for no sample or a zero value.
    """
    return found is None or found == 0


class UsageCounterTests(ExporterCase):
    """The calls of an AI session after the hook text count as usage."""

    def test_new_names_are_in_the_fixed_list(self) -> None:
        for name in NEW:
            with self.subTest(name=name):
                self.assertIn(name, obs_metrics.METRICS)

    def test_calls_after_the_hook_text_count(self) -> None:
        exporter = self.exporter()
        self.append(
            "calls.jsonl",
            self.call("hook prompt", 5, actor=CLAUDE),
            self.call("search", 30, actor=CLAUDE),
            self.call("search", 30, actor=CLAUDE),
            self.call("open", 10, actor=CLAUDE),
            self.call("know context", 10, actor=CLAUDE),
            self.call("know search", 10, actor=CLAUDE),
        )
        body = self.body(exporter, self.now)
        wanted = (("search", 2), ("open", 1), ("know", 2))
        for cmd, number in wanted:
            with self.subTest(cmd=cmd):
                found = value(body, USAGE, provider="claude", cmd=cmd)
                self.assertEqual(found, number)
        found = value(body, PROMPTS, provider="claude")
        self.assertEqual(found, 1)
        self.assert_fixed(body)

    def test_a_call_before_the_hook_text_does_not_count(self) -> None:
        exporter = self.exporter()
        self.append(
            "calls.jsonl",
            self.call("search", 30, actor=CODEX),
            self.call("hook prompt", 5, actor=CODEX),
            self.call("search", 30, actor=CODEX),
        )
        body = self.body(exporter, self.now)
        found = value(body, USAGE, provider="codex", cmd="search")
        self.assertEqual(found, 1)
        self.assertEqual(value(body, PROMPTS, provider="codex"), 1)

    def test_hook_text_of_one_session_does_not_count_another(self) -> None:
        exporter = self.exporter()
        self.append(
            "calls.jsonl",
            self.call("hook prompt", 5, actor=CLAUDE),
            self.call("search", 30, actor=CODEX),
            self.call("search", 30, actor=CLAUDE),
        )
        body = self.body(exporter, self.now)
        self.assertTrue(zero(value(body, USAGE, provider="codex")))
        found = value(body, USAGE, provider="claude", cmd="search")
        self.assertEqual(found, 1)

    def test_person_and_learning_calls_do_not_count(self) -> None:
        exporter = self.exporter()
        self.append(
            "calls.jsonl",
            self.call("hook prompt", 5, actor="user"),
            self.call("search", 30, actor="user"),
            self.call("hook prompt", 5, actor=CLAUDE),
            self.call("search", 30, actor=CLAUDE, learning=True),
        )
        body = self.body(exporter, self.now)
        self.assertTrue(zero(value(body, USAGE, cmd="search")))
        self.assertEqual(value(body, PROMPTS, provider="claude"), 1)

    def test_counts_grow_over_collects(self) -> None:
        exporter = self.exporter()
        self.append(
            "calls.jsonl",
            self.call("hook prompt", 5, actor=CLAUDE),
            self.call("search", 30, actor=CLAUDE),
        )
        self.body(exporter, self.now)
        self.append("calls.jsonl", self.call("search", 30, actor=CLAUDE))
        body = self.body(exporter, self.now + 60)
        found = value(body, USAGE, provider="claude", cmd="search")
        self.assertEqual(found, 2)

    def test_page_holds_no_session_tag(self) -> None:
        exporter = self.exporter()
        self.append(
            "calls.jsonl",
            self.call("hook prompt", 5, actor=CLAUDE),
            self.call("open", 10, actor=CLAUDE),
        )
        body = self.body(exporter, self.now)
        found = value(body, USAGE, provider="claude", cmd="open")
        self.assertEqual(found, 1)
        self.assertNotIn("aaaabbbbcccc", body)
        self.assert_fixed(body)


class LiveRatingGaugeTests(ExporterCase):
    """The ratings of ``status.json`` give a gauge at each collect."""

    def beat(self, **ratings: Any) -> None:
        """Write a fresh heartbeat with a ``start_ratings`` value.

        Args:
            **ratings: The fields of the ``start_ratings`` value.
        """
        self.status(
            last_pass_at=self.now - 5,
            alive_at=None,
            interval_s=60.0,
            pid=4242,
            failed=0,
            start_ratings={"at": self.now - 5, **ratings},
        )

    def test_status_ratings_give_the_gauge(self) -> None:
        self.beat(
            by_provider={"claude": STATES},
            unresolved_by_provider={"claude": 4},
        )
        body = self.body(self.exporter(), self.now)
        for state, number in (*STATES.items(), ("unresolved", 4)):
            with self.subTest(state=state):
                found = value(body, RATINGS, provider="claude", state=state)
                self.assertEqual(found, number)
        self.assert_fixed(body)

    def test_new_ratings_show_without_a_stats_run(self) -> None:
        exporter = self.exporter()
        self.beat(by_provider={"codex": STATES}, unresolved_by_provider={})
        self.body(exporter, self.now)
        runs = self.stats_runs
        self.beat(
            by_provider={"codex": STATES | {"useful": 9}},
            unresolved_by_provider={},
        )
        body = self.body(exporter, self.now + 60)
        self.assertEqual(self.stats_runs, runs)
        found = value(body, RATINGS, provider="codex", state="useful")
        self.assertEqual(found, 9)

    def test_bad_values_give_no_sample(self) -> None:
        self.beat(
            by_provider={
                "claude": {"useful": "many", "noise": -1},
                "Bad Name!": {"useful": 2},
                "codex": STATES,
            },
            unresolved_by_provider={"codex": True},
        )
        body = self.body(self.exporter(), self.now)
        claude = {"provider": "claude"}
        self.assertIsNone(value(body, RATINGS, state="useful", **claude))
        self.assertIsNone(value(body, RATINGS, state="noise", **claude))
        codex = {"provider": "codex"}
        self.assertIsNone(value(body, RATINGS, state="unresolved", **codex))
        self.assertEqual(value(body, RATINGS, state="useful", **codex), 3)
        self.assertNotIn("Bad Name", body)
        self.assert_fixed(body)

    def test_no_value_gives_no_sample(self) -> None:
        exporter = self.exporter()
        self.fresh(self.now - 5)
        body = self.body(exporter, self.now)
        self.assertIsNone(value(body, RATINGS))
        self.beat(by_provider={"claude": STATES}, unresolved_by_provider={})
        body = self.body(exporter, self.now + 60)
        found = value(body, RATINGS, provider="claude", state="noise")
        self.assertEqual(found, 1)

    def test_stats_gauge_gets_the_unresolved_state(self) -> None:
        self.fresh(self.now - 5)
        self.stats_answer = {
            "start_ratings": {
                "by_provider": {"claude": STATES},
                "unresolved_by_provider": {"claude": 43},
            }
        }
        body = self.body(self.exporter(), self.now)
        name = "muninn_stats_start_ratings"
        found = value(body, name, provider="claude", state="unresolved")
        self.assertEqual(found, 43)
        found = value(body, name, provider="claude", state="unassessed")
        self.assertEqual(found, 7)
        self.assert_fixed(body)


def board_panels() -> list[tuple[str, list[str]]]:
    """Return the row title and the queries of each panel of the board.

    Returns:
        One pair for each panel that is not a row, in order.
    """
    board: dict[str, Any] = json.loads(BOARD.read_text())
    flat: list[dict[str, Any]] = []
    for panel in board["panels"]:
        flat.append(panel)
        flat.extend(panel.get("panels", []))
    out: list[tuple[str, list[str]]] = []
    row = ""
    for panel in flat:
        if panel.get("type") == "row":
            row = str(panel.get("title", "")).strip().lower()
            continue
        targets = panel.get("targets", [])
        exprs = [str(t["expr"]) for t in targets if t.get("expr")]
        out.append((row, exprs))
    return out


class BoardTests(unittest.TestCase):
    """One panel of the row "value" shows usage and ratings together."""

    def test_value_row_has_a_panel_with_usage_and_ratings(self) -> None:
        rows = [
            row
            for row, exprs in board_panels()
            if all(name in " ".join(exprs) for name in NEW)
        ]
        self.assertIn("value", rows)


if __name__ == "__main__":
    unittest.main()
