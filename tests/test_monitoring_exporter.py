"""Exporter contract: fixed names, counts from the logs, rules and stats.

The tests give the exporter synthetic logs in a temp data dir and an
explicit clock. No test opens a real store or runs a real ``stats``.
"""

from __future__ import annotations

import json
import stat
import unittest

from muninn import obs_metrics, obs_status
from tests.monitoring_support import (
    COMMANDS,
    EDGES,
    ERRORS,
    FREE,
    LABELS,
    METRICS,
    RULES,
    SHA,
    ExporterCase,
    edges,
    searches,
    value,
)


class FixedListTests(ExporterCase):
    """The names, labels and rule codes come from fixed lists."""

    def test_lists_hold_the_design_names(self) -> None:
        self.assertEqual(obs_metrics.LABELS, LABELS)
        self.assertEqual(len(obs_metrics.RULES), 9)
        self.assertEqual(set(obs_metrics.RULES), RULES)
        self.assertLessEqual(METRICS, obs_metrics.METRICS)
        self.assertLessEqual(COMMANDS, obs_metrics.COMMANDS)
        self.assertLessEqual(ERRORS, obs_metrics.ERRORS)
        self.assertEqual(obs_metrics.DEFAULT_PORT, 9479)

    def test_output_holds_no_free_text(self) -> None:
        self.fresh(self.now - 5)
        self.stats_answer = {
            "events": {"prompt": 3, FREE: 5},
            "knowledge": {"<b>x</b>": 1, "active": 2},
            "tombstones": {"line": 1},
            "distinct_texts": 7,
            "hash_mismatches": 0,
            "reread": {"pending": 0, "of": 4},
        }
        exporter = self.exporter()
        self.append(
            "calls.jsonl",
            self.call(FREE, 3.0, error=FREE, actor="claude:" + FREE),
            self.call("search", 9.0, query_sha12=SHA, detail=FREE),
            self.call("open", 2.0, exit="x"),
        )
        self.append(
            "poller.log",
            self.event("crash", exc="FreeTextError"),
            self.event(FREE),
        )
        body = self.body(exporter, self.now)
        self.assert_fixed(body)
        for text in (FREE, SHA, "claude:", "FreeTextError", "<b>"):
            self.assertNotIn(text, body)
        self.assertEqual(self.stats_runs, 1)
        self.assertIsNotNone(value(body, "muninn_stats_run_seconds"))
        prompts = value(body, "muninn_stats_events", event="prompt")
        self.assertEqual(prompts, 3)


class CallLogTests(ExporterCase):
    """The exporter counts the call lines that come after its start."""

    def test_issue_example_line(self) -> None:
        exporter = self.exporter()
        self.append("calls.jsonl", self.call("search", 120.0))
        body = self.body(exporter, self.now)
        self.assertIn(
            'muninn_calls_total{cmd="search",exit="0",error=""} 1',
            body.splitlines(),
        )

    def test_counts_only_new_lines(self) -> None:
        self.append("calls.jsonl.1", self.call("search", 1.0))
        self.append(
            "calls.jsonl",
            self.call("search", 1.0),
            self.call("open", 1.0),
        )
        exporter = self.exporter()
        self.append(
            "calls.jsonl",
            self.call("search", 2.0),
            self.call("search", 5240.2, exit=4, error="store_unavailable"),
        )
        body = self.body(exporter, self.now)
        busy = value(
            body,
            "muninn_calls_total",
            cmd="search",
            exit="4",
            error="store_unavailable",
        )
        self.assertEqual(searches(body), 1)
        self.assertEqual(busy, 1)
        self.assertFalse(value(body, "muninn_calls_total", cmd="open"))

    def test_rotation_keeps_each_line(self) -> None:
        self.append("calls.jsonl", self.call("open", 1.0))
        exporter = self.exporter()
        self.append("calls.jsonl", self.call("search", 1.0))
        (self.home / "calls.jsonl").rename(self.home / "calls.jsonl.1")
        self.append(
            "calls.jsonl",
            self.call("search", 1.0),
            self.call("search", 1.0),
        )
        self.assertEqual(searches(self.body(exporter, self.now)), 3)

    def test_torn_line_waits_for_its_end(self) -> None:
        exporter = self.exporter()
        text = json.dumps(self.call("search", 1.0))
        log = self.home / "calls.jsonl"
        with log.open("a", encoding="utf-8") as handle:
            handle.write(text[:10])
        self.assertFalse(searches(self.body(exporter, self.now)))
        with log.open("a", encoding="utf-8") as handle:
            handle.write(text[10:] + "\n")
        self.assertEqual(searches(self.body(exporter, self.now + 1)), 1)

    def test_skips_lines_that_are_not_objects(self) -> None:
        exporter = self.exporter()
        with (self.home / "calls.jsonl").open("a", encoding="utf-8") as log:
            log.write('not json\n[1, 2]\n"text"\n{"cmd": \n')
        self.append("calls.jsonl", self.call("search", 1.0))
        body = self.body(exporter, self.now)
        self.assertEqual(searches(body), 1)
        self.assert_fixed(body)

    def test_buckets_put_lock_waits_in_their_own_band(self) -> None:
        exporter = self.exporter()
        self.append(
            "calls.jsonl",
            self.call("search", 5240.2, exit=4, error="store_unavailable"),
        )
        counts = edges(self.body(exporter, self.now), "search")
        self.assertLessEqual(set(EDGES), set(counts))
        self.assertEqual(counts[4.9], 0)
        self.assertEqual(counts[5.5], 1)
        self.assertEqual(counts[float("inf")], 1)

    def test_lookups_count_miss_flags(self) -> None:
        exporter = self.exporter()
        self.append(
            "calls.jsonl",
            self.call("search", 1.0, stages={"miss_zero": 1, "returned": 0}),
            self.call("search", 1.0, stages={"returned": 2}),
        )
        body = self.body(exporter, self.now)
        name = "muninn_retrieval_lookups_total"
        every = value(body, name, cmd="search", state="all")
        misses = value(body, name, cmd="search", state="miss_zero")
        self.assertEqual(every, 2)
        self.assertEqual(misses, 1)


class SourceTests(ExporterCase):
    """The poller, install and disk gauges come from their files."""

    def test_gauges_come_from_the_heartbeat(self) -> None:
        self.fresh(self.now - 30, pid=4242)
        (self.home / "muninn.sqlite").write_bytes(b"x" * 1234)
        body = self.body(self.exporter(), self.now)
        age = value(body, "muninn_poller_index_age_seconds")
        self.assertIsNotNone(age)
        self.assertAlmostEqual(age or 0.0, 30, delta=1)
        self.assertEqual(value(body, "muninn_poller_pid"), 4242)
        self.assertEqual(value(body, "muninn_store_bytes"), 1234)
        self.assertGreater(value(body, "muninn_disk_free_bytes") or 0, 0)
        self.assertEqual(value(body, "muninn_exporter_up"), 1)

    def test_crash_and_start_events_count(self) -> None:
        self.fresh(self.now - 5)
        exporter = self.exporter()
        exporter.collect(self.now)
        self.append(
            "poller.log",
            self.event("crash", exc="PauseRefusedError"),
            self.event("start", pid=5151, interval_s=60.0),
        )
        body = self.body(exporter, self.now + 1)
        self.assertEqual(value(body, "muninn_poller_crash_total"), 1)
        self.assertEqual(value(body, "muninn_poller_restart_total"), 1)
        crash = value(body, "muninn_alert_active", rule="poller_crash")
        restart = value(body, "muninn_alert_active", rule="poller_restart")
        self.assertEqual(crash, 1)
        self.assertEqual(restart, 1)

    def test_install_gauges_follow_install_log(self) -> None:
        self.install_line(self.now - 10)
        body = self.body(self.exporter(), self.now)
        last = value(body, "muninn_install_last_timestamp_seconds")
        self.assertEqual(value(body, "muninn_install_active"), 1)
        self.assertAlmostEqual(last or 0.0, self.now - 10, delta=1)

    def test_old_install_is_not_active(self) -> None:
        self.install_line(self.now - 600)
        body = self.body(self.exporter(), self.now)
        self.assertEqual(value(body, "muninn_install_active"), 0)


class RuleTests(ExporterCase):
    """The rules use windows in memory and stay off during installs."""

    def test_poller_stale_needs_five_minutes(self) -> None:
        self.status(last_pass_at=self.now - 400, interval_s=60.0, pid=1)
        exporter = self.exporter()
        self.assertEqual(self.rule(exporter, self.now, "poller_stale"), 0)
        later = self.now + 299
        self.assertEqual(self.rule(exporter, later, "poller_stale"), 0)
        later = self.now + 300
        self.assertEqual(self.rule(exporter, later, "poller_stale"), 1)

    def test_install_silences_poller_stale(self) -> None:
        self.status(last_pass_at=self.now - 400, interval_s=60.0, pid=1)
        self.install_line(self.now - 500)
        exporter = self.exporter()
        for at in (self.now, self.now + 299, self.now + 300):
            self.assertEqual(self.rule(exporter, at, "poller_stale"), 0)

    def test_crash_alert_ends_after_fifteen_minutes(self) -> None:
        exporter = self.exporter()
        self.append("poller.log", self.event("crash", exc="OSError"))
        self.assertEqual(self.rule(exporter, self.now, "poller_crash"), 1)
        later = self.now + 901
        self.assertEqual(self.rule(exporter, later, "poller_crash"), 0)

    def test_reads_failing_without_install(self) -> None:
        exporter = self.exporter()
        self.append(
            "calls.jsonl",
            self.call("search", 5240.2, exit=4, error="store_unavailable"),
        )
        self.assertEqual(self.rule(exporter, self.now, "reads_failing"), 1)

    def test_install_silences_reads_failing(self) -> None:
        self.install_line(self.now - 10)
        exporter = self.exporter()
        self.append(
            "calls.jsonl",
            self.call("search", 5240.2, exit=4, error="store_unavailable"),
        )
        self.assertEqual(self.rule(exporter, self.now, "reads_failing"), 0)

    def test_reread_silences_reads_failing(self) -> None:
        self.fresh(self.now - 5)
        self.stats_answer = {"reread": {"pending": 5, "of": 9}}
        exporter = self.exporter()
        self.append(
            "calls.jsonl",
            self.call("search", 5240.2, exit=4, error="store_unavailable"),
        )
        self.assertEqual(self.rule(exporter, self.now, "reads_failing"), 0)
        self.assertEqual(self.stats_runs, 1)

    def test_pass_failed_reads_the_heartbeat(self) -> None:
        self.fresh(self.now - 5, failed=2)
        exporter = self.exporter()
        self.assertEqual(self.rule(exporter, self.now, "pass_failed"), 1)

    def test_new_pid_is_a_restart(self) -> None:
        self.fresh(self.now - 5, pid=1)
        exporter = self.exporter()
        self.assertEqual(self.rule(exporter, self.now, "poller_restart"), 0)
        self.fresh(self.now + 55, pid=2)
        later = self.now + 60
        self.assertEqual(self.rule(exporter, later, "poller_restart"), 1)

    def test_install_silences_a_restart(self) -> None:
        self.fresh(self.now - 5, pid=1)
        exporter = self.exporter()
        exporter.collect(self.now)
        self.fresh(self.now + 55, pid=2)
        self.install_line(self.now + 50)
        later = self.now + 60
        self.assertEqual(self.rule(exporter, later, "poller_restart"), 0)

    def test_hash_mismatch_comes_from_stats(self) -> None:
        self.fresh(self.now - 5)
        self.stats_answer = {"hash_mismatches": 1}
        exporter = self.exporter()
        self.assertEqual(self.rule(exporter, self.now, "hash_mismatch"), 1)

    def test_slow_prompt_hook(self) -> None:
        exporter = self.exporter()
        self.append("calls.jsonl", *[self.call("hook prompt", 300.0)] * 25)
        self.assertEqual(self.rule(exporter, self.now, "hook_slow"), 1)

    def test_fast_prompt_hook(self) -> None:
        exporter = self.exporter()
        self.append("calls.jsonl", *[self.call("hook prompt", 1.0)] * 25)
        self.assertEqual(self.rule(exporter, self.now, "hook_slow"), 0)

    def test_slow_searches(self) -> None:
        exporter = self.exporter()
        self.append("calls.jsonl", *[self.call("search", 5000.0)] * 25)
        self.assertEqual(self.rule(exporter, self.now, "search_slow"), 1)

    def test_one_slow_call_is_no_alert(self) -> None:
        exporter = self.exporter()
        fast, slow = (self.call("search", ms) for ms in (1.0, 5000.0))
        for calls, active in (([fast] * 19 + [slow], 0), ([slow] * 2, 1)):
            self.append("calls.jsonl", *calls)
            found = self.rule(exporter, self.now, "search_slow")
            self.assertEqual(found, active)

    def test_learning_calls_count_by_error_and_not_by_time(self) -> None:
        self.fresh(self.now - 5)
        exporter = self.exporter()
        slow = self.call("search", 5000.0, learning=True)
        self.append("calls.jsonl", *[slow] * 25)
        body = self.body(exporter, self.now)
        for code in ("search_slow", "reads_failing"):
            gauge = value(body, "muninn_alert_active", rule=code)
            self.assertEqual(gauge, 0, code)
        self.append("calls.jsonl", slow | {"error": "store_unavailable"})
        self.assertEqual(self.rule(exporter, self.now, "reads_failing"), 1)

    def test_exporter_down_without_a_scrape(self) -> None:
        exporter = self.exporter()
        exporter.collect(self.now + 301)
        body = exporter.scrape(self.now + 302)
        down = value(body, "muninn_alert_active", rule="exporter_down")
        self.assertEqual(down, 1)
        later = self.now + 303
        self.assertEqual(self.rule(exporter, later, "exporter_down"), 0)

    def test_each_rule_has_a_gauge(self) -> None:
        body = self.body(self.exporter(), self.now)
        for code in RULES:
            gauge = value(body, "muninn_alert_active", rule=code)
            self.assertIn(gauge, (0, 1), code)


class AlertsFileTests(ExporterCase):
    """Each collect writes a private alerts.json with codes and a time."""

    def read_alerts(self) -> dict[str, object]:
        """Read alerts.json and check that it is private.

        Returns:
            The object in the file.
        """
        path = self.home / "alerts.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        return json.loads(path.read_text(encoding="utf-8"))

    def test_file_holds_the_active_codes(self) -> None:
        self.fresh(self.now - 5)
        exporter = self.exporter()
        self.append("poller.log", self.event("crash", exc="OSError"))
        exporter.collect(self.now)
        found = self.read_alerts()
        self.assertEqual(set(found), {"at", "alerts"})
        self.assertEqual(found["alerts"], ["poller_crash"])
        self.assertAlmostEqual(float(str(found["at"])), self.now, delta=1)

    def test_file_is_written_without_alerts(self) -> None:
        self.fresh(self.now - 5)
        self.exporter().collect(self.now)
        self.assertEqual(self.read_alerts()["alerts"], [])

    def test_shorter_rewrite_leaves_no_old_bytes(self) -> None:
        self.fresh(self.now - 5, failed=2)
        exporter = self.exporter()
        self.append("poller.log", self.event("crash", exc="OSError"))
        exporter.collect(self.now)
        first = self.read_alerts()["alerts"]
        self.assertEqual(first, ["pass_failed", "poller_crash"])
        later = self.now + 1000
        self.fresh(later - 5)
        exporter.scrape(later)
        exporter.collect(later)
        found = self.read_alerts()
        self.assertEqual(found["alerts"], [])
        self.assertAlmostEqual(float(str(found["at"])), later, delta=1)

    def test_data_dir_holds_only_known_files(self) -> None:
        self.fresh(self.now - 5)
        self.append("calls.jsonl", self.call("search", 1.0))
        self.append("poller.log", self.event("start", pid=7))
        self.exporter().collect(self.now)
        self.assertIn("alerts.json", obs_status.DATA_FILES)
        names = {path.name for path in self.home.iterdir()}
        self.assertLessEqual(names, obs_status.DATA_FILES)


class StatsRunTests(ExporterCase):
    """The exporter runs stats at most daily, and only when all is calm."""

    def test_runs_once_a_day_when_idle(self) -> None:
        self.fresh(self.now - 5)
        exporter = self.exporter()
        exporter.collect(self.now)
        self.fresh(self.now + 55)
        exporter.collect(self.now + 60)
        self.assertEqual(self.stats_runs, 1)
        day = self.now + 86400
        self.fresh(day - 5)
        exporter.collect(day + 1)
        self.assertEqual(self.stats_runs, 2)

    def test_skips_during_a_poller_pass(self) -> None:
        self.status(
            last_pass_at=self.now - 30,
            alive_at=self.now - 2,
            interval_s=60.0,
            pid=1,
        )
        exporter = self.exporter()
        exporter.collect(self.now)
        self.assertEqual(self.stats_runs, 0)
        self.fresh(self.now + 20)
        exporter.collect(self.now + 25)
        self.assertEqual(self.stats_runs, 1)

    def test_skips_during_an_install(self) -> None:
        self.fresh(self.now - 5)
        self.install_line(self.now - 5)
        self.exporter().collect(self.now)
        self.assertEqual(self.stats_runs, 0)

    def test_skips_a_stale_poller(self) -> None:
        self.fresh(self.now - 1000)
        self.exporter().collect(self.now)
        self.assertEqual(self.stats_runs, 0)

    def test_scrape_never_runs_stats(self) -> None:
        self.fresh(self.now - 5)
        exporter = self.exporter()
        for _ in range(50):
            exporter.scrape(self.now)
        self.assertEqual(self.stats_runs, 0)

    def test_stats_env_turns_off_the_call_log(self) -> None:
        env = obs_metrics.stats_env({"PATH": "/usr/bin"}, self.home)
        self.assertEqual(env["MUNINN_NO_CALLLOG"], "1")
        self.assertEqual(env["MUNINN_HOME"], str(self.home))
        self.assertEqual(env["PATH"], "/usr/bin")


if __name__ == "__main__":
    unittest.main()
