"""Exporter gauges from passes and stats, and the default stats runner.

The tests use a temp data dir and fakes. No test opens a real store, runs
a real ``stats`` or starts a child process.
"""

from __future__ import annotations

import sqlite3
import subprocess
import tempfile
import unittest
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

from muninn import obs, obs_metrics, store
from tests.monitoring_support import ExporterCase, value

Run = Callable[..., subprocess.CompletedProcess[Any]]


def fake_run(stdout: str, code: int = 0) -> Run:
    """Make a stand-in for ``subprocess.run`` with a fixed answer.

    Args:
        stdout: The text that the child prints.
        code: The exit code of the child.

    Returns:
        A function that returns a finished process.
    """

    def run(
        args: Sequence[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[Any]:
        text = any(
            kwargs.get(key)
            for key in ("text", "encoding", "universal_newlines")
        )
        out: str | bytes = stdout if text else stdout.encode()
        err: str | bytes = "" if text else b""
        return subprocess.CompletedProcess(args, code, out, err)

    return run


class PassGaugeTests(ExporterCase):
    """The pass events give the pass histogram and the failed count."""

    def test_pass_events_give_gauges(self) -> None:
        self.fresh(self.now - 5)
        exporter = self.exporter()
        self.append(
            "poller.log",
            self.event("pass", duration_s=1.6, failed=0, passes=1),
            self.event("pass", duration_s=7.0, failed=2, passes=2),
        )
        body = self.body(exporter, self.now)
        name = "muninn_poller_pass_duration_seconds"
        self.assertEqual(value(body, name + "_count"), 2)
        self.assertAlmostEqual(value(body, name + "_sum") or 0.0, 8.6)
        failed = value(body, "muninn_poller_pass_failed_total")
        self.assertEqual(failed, 1)


class PollerAgeTests(ExporterCase):
    """The stale rule uses the newer of alive_at and last_pass_at."""

    def beat(self, at: float, alive: float | None) -> None:
        """Write a heartbeat with an old pass and a given alive time.

        Args:
            at: The clock of the next collect.
            alive: The age of alive_at in seconds, or None for no value.
        """
        self.status(
            last_pass_at=self.now - 4000,
            alive_at=None if alive is None else at - alive,
            interval_s=60.0,
            pid=4242,
            failed=0,
        )

    def stale_after(self, alive: float | None) -> float | None:
        """Collect over 310 s and read the stale rule at the end.

        Args:
            alive: The age of alive_at at each collect, or None.

        Returns:
            The gauge of poller_stale after the last collect.
        """
        exporter = self.exporter()
        found: float | None = None
        for step in (0.0, 150.0, 310.0):
            at = self.now + step
            self.beat(at, alive)
            found = self.rule(exporter, at, "poller_stale")
        return found

    def test_fresh_alive_at_is_not_stale(self) -> None:
        self.assertEqual(self.stale_after(5.0), 0)

    def test_old_pass_without_alive_at_is_stale(self) -> None:
        self.assertEqual(self.stale_after(None), 1)

    def test_future_alive_at_is_stale(self) -> None:
        self.assertEqual(self.stale_after(-600.0), 1)


class MissingValueTests(ExporterCase):
    """A value that is missing or not a count gives no sample."""

    def test_bad_stats_values_give_no_sample(self) -> None:
        self.fresh(self.now - 5)
        self.stats_answer = {
            "events": {"prompt": "many", "tool": 2},
            "distinct_texts": "seven",
            "raw_lines": None,
            "flags": {"redacted": 0},
        }
        body = self.body(self.exporter(), self.now)
        self.assertEqual(self.stats_runs, 1)
        self.assertEqual(value(body, "muninn_stats_events", event="tool"), 2)
        gone: list[tuple[str, dict[str, str]]] = [
            ("muninn_stats_events", {"event": "prompt"}),
            ("muninn_stats_distinct_texts", {}),
            ("muninn_stats_raw_lines", {}),
            ("muninn_stats_hash_mismatches", {}),
            ("muninn_stats_marker_texts", {}),
            ("muninn_stats_review_requests", {}),
        ]
        for name, labels in gone:
            with self.subTest(name=name):
                self.assertIsNone(value(body, name, **labels))
        self.assert_fixed(body)

    def test_no_heartbeat_and_no_store_give_no_sample(self) -> None:
        body = self.body(self.exporter(), self.now)
        for name in ("muninn_poller_index_age_seconds", "muninn_store_bytes"):
            with self.subTest(name=name):
                self.assertIsNone(value(body, name))
        self.assertEqual(value(body, "muninn_exporter_up"), 1)


class StatsGaugeTests(ExporterCase):
    """The daily stats answer gives the muninn_stats_ gauges."""

    def test_stats_answer_gives_gauges(self) -> None:
        self.fresh(self.now - 5)
        ratings = {"useful": 10, "noise": 2, "uncertain": 0}
        self.stats_answer = {
            "events": {"prompt": 3},
            "knowledge": {"active": 2},
            "tombstones": {"line": 1},
            "distinct_texts": 7,
            "raw_lines": 9,
            "hash_mismatches": 0,
            "flags": {"marker": 4, "redacted": 0},
            "reread": {"pending": 5, "of": 8},
            "start_ratings": {
                "by_provider": {"claude": {**ratings, "unassessed": 620}}
            },
            "ai_commands": {
                "sessions_with_lookups": 27,
                "sessions_without_lookups": 325,
            },
            "review": {"requests_by_state": {"pending": 4}},
        }
        body = self.body(self.exporter(), self.now)
        wanted: list[tuple[str, dict[str, str], float]] = [
            ("muninn_stats_events", {"event": "prompt"}, 3),
            ("muninn_stats_knowledge", {"state": "active"}, 2),
            ("muninn_stats_tombstones", {"state": "line"}, 1),
            ("muninn_stats_distinct_texts", {}, 7),
            ("muninn_stats_raw_lines", {}, 9),
            ("muninn_stats_hash_mismatches", {}, 0),
            ("muninn_stats_marker_texts", {}, 4),
            ("muninn_reread_pending", {}, 5),
            (
                "muninn_stats_start_ratings",
                {"provider": "claude", "state": "useful"},
                10,
            ),
            (
                "muninn_stats_start_ratings",
                {"provider": "claude", "state": "unassessed"},
                620,
            ),
            (
                "muninn_stats_ai_command_sessions",
                {"state": "with_lookups"},
                27,
            ),
            (
                "muninn_stats_ai_command_sessions",
                {"state": "without_lookups"},
                325,
            ),
            ("muninn_stats_review_requests", {"state": "pending"}, 4),
        ]
        for name, labels, number in wanted:
            with self.subTest(name=name, labels=labels):
                self.assertIn(name, obs_metrics.METRICS)
                self.assertEqual(value(body, name, **labels), number)
        self.assert_fixed(body)

    def test_failed_stats_counts_as_the_day_run(self) -> None:
        self.fresh(self.now - 5)
        self.stats_answer = None
        exporter = self.exporter()
        exporter.collect(self.now)
        self.fresh(self.now + 55)
        exporter.collect(self.now + 60)
        self.fresh(self.now + 115)
        exporter.collect(self.now + 120)
        self.assertEqual(self.stats_runs, 1)

    def test_collect_opens_no_store(self) -> None:
        self.fresh(self.now - 5)
        (self.home / "muninn.sqlite").write_bytes(b"x" * 10)
        exporter = self.exporter()
        self.append("calls.jsonl", self.call("search", 1.0))
        ro = mock.patch.object(store, "connect_ro", wraps=store.connect_ro)
        raw = mock.patch.object(sqlite3, "connect", wraps=sqlite3.connect)
        doc = mock.patch.object(obs, "doctor")
        with ro as reader, raw as opener, doc as doctor:
            exporter.collect(self.now)
            exporter.collect(self.now + 60)
        reader.assert_not_called()
        opener.assert_not_called()
        doctor.assert_not_called()
        self.assertFalse((self.home / "writer.lock").exists())


class RunStatsTests(unittest.TestCase):
    """The default stats runner runs stats in a child without a log."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def test_runs_stats_without_the_call_log(self) -> None:
        answer = fake_run('{"raw_lines": 3}')
        with mock.patch.object(subprocess, "run", side_effect=answer) as run:
            found = obs_metrics.run_stats(self.home)
        self.assertEqual(found, {"raw_lines": 3})
        run.assert_called_once()
        self.assertEqual(list(run.call_args.args[0])[-1], "stats")
        kwargs = run.call_args.kwargs
        self.assertEqual(kwargs["env"]["MUNINN_NO_CALLLOG"], "1")
        self.assertEqual(kwargs["env"]["MUNINN_HOME"], str(self.home))
        self.assertEqual(kwargs["timeout"], 600)

    def test_failures_give_none(self) -> None:
        sides: tuple[object, ...] = (
            fake_run('{"raw_lines": 3}', 1),
            fake_run("not json"),
            fake_run("[1, 2]"),
            subprocess.TimeoutExpired(["muninn", "stats"], 600),
            OSError("no such program"),
        )
        for side in sides:
            patch = mock.patch.object(subprocess, "run", side_effect=side)
            with self.subTest(side=repr(side)), patch:
                self.assertIsNone(obs_metrics.run_stats(self.home))


if __name__ == "__main__":
    unittest.main()
