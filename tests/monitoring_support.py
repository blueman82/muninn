"""Shared parts of the exporter tests: page parsing and a temp data dir.

The helpers read the Prometheus text that the exporter writes. The base
case gives each test synthetic logs and an explicit clock.
"""

from __future__ import annotations

import json
import re
import tempfile
import time
import unittest
from collections.abc import Mapping
from pathlib import Path

from muninn import obs_metrics

FREE = "Free text that a person typed"
SHA = "0123456789ab"
BUCKET = "muninn_call_duration_seconds_bucket"
LINE = re.compile(r"([a-z_]+)(?:\{(.*)\})? (\S+)")
PAIR = re.compile(r'([a-z_]+)="([^"\\\n]*)"')
CODE = re.compile(r"[a-z0-9_]{1,40}")
NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?(?:e[+-]?[0-9]+)?")
SUFFIXES = ("_bucket", "_sum", "_count")
EDGES = (0.005, 0.025, 0.1, 0.25, 1.0, 2.5, 4.9, 5.5, 10.0, 30.0, 120.0)
LABELS = frozenset(
    {"cmd", "exit", "error", "provider", "state", "event", "rule", "le"}
)
RULES = frozenset(
    {
        "poller_stale",
        "poller_crash",
        "reads_failing",
        "pass_failed",
        "poller_restart",
        "hash_mismatch",
        "hook_slow",
        "reads_waiting",
        "search_slow",
        "exporter_down",
    }
)
METRICS = frozenset(
    {
        "muninn_calls_total",
        "muninn_call_duration_seconds",
        "muninn_poller_index_age_seconds",
        "muninn_poller_pass_duration_seconds",
        "muninn_poller_pass_failed_total",
        "muninn_poller_crash_total",
        "muninn_poller_restart_total",
        "muninn_poller_pid",
        "muninn_install_active",
        "muninn_install_last_timestamp_seconds",
        "muninn_reread_pending",
        "muninn_store_bytes",
        "muninn_disk_free_bytes",
        "muninn_stats_run_seconds",
        "muninn_retrieval_lookups_total",
        "muninn_alert_active",
        "muninn_exporter_up",
    }
)
COMMANDS = frozenset(
    {
        "search",
        "open",
        "session",
        "quote-check",
        "doctor",
        "stats",
        "hook prompt",
        "hook session-start",
        "hook session-end",
        "hook pre-compact",
        "know context",
        "know show",
    }
)
ERRORS = frozenset(
    {
        "store_unavailable",
        "not_found",
        "empty",
        "review_enqueue_busy",
        "busy",
        "refused",
        "hot_journal",
    }
)
Sample = tuple[str, dict[str, str], float]


def samples(body: str) -> list[Sample]:
    """Parse the sample lines of a metrics page.

    Args:
        body: The text that a scrape returns.

    Returns:
        The name, the labels and the value of each sample line.

    Raises:
        ValueError: If a line does not have the sample form.
    """
    out: list[Sample] = []
    for line in body.splitlines():
        if not line or line.startswith("#"):
            continue
        match = LINE.fullmatch(line)
        if match is None:
            raise ValueError(f"not a sample line: {line!r}")
        name, raw, number = match.groups()
        labels = dict(PAIR.findall(raw or ""))
        if raw and ",".join(f'{k}="{v}"' for k, v in labels.items()) != raw:
            raise ValueError(f"bad labels: {line!r}")
        out.append((name, labels, float(number)))
    return out


def value(body: str, name: str, **labels: str) -> float | None:
    """Find the value of the first sample with a name and labels.

    Args:
        body: The text that a scrape returns.
        name: The sample name.
        **labels: The labels that the sample must have.

    Returns:
        The value, or None when no sample matches.
    """
    for found, have, number in samples(body):
        if found == name and labels.items() <= have.items():
            return number
    return None


def searches(body: str) -> float | None:
    """Find the count of the search calls that ended with exit 0.

    Args:
        body: The text that a scrape returns.

    Returns:
        The count, or None when the page has no such sample.
    """
    return value(
        body,
        "muninn_calls_total",
        cmd="search",
        exit="0",
        error="",
    )


def edges(body: str, cmd: str) -> dict[float, float]:
    """Map each bucket edge of one command to its count.

    Args:
        body: The text that a scrape returns.
        cmd: The command label of the histogram.

    Returns:
        The count of each edge. The key ``inf`` holds the +Inf bucket.
    """
    return {
        float(labels["le"]): number
        for name, labels, number in samples(body)
        if name == BUCKET and labels.get("cmd") == cmd
    }


def allowed(key: str, text: str) -> bool:
    """Tell if a label value comes from a fixed list or a code.

    Args:
        key: The label name.
        text: The label value.

    Returns:
        True when the value passes the rule for its label.
    """
    if key == "cmd":
        return text in obs_metrics.COMMANDS or text == "other"
    if key == "error":
        return text in obs_metrics.ERRORS or text in ("", "other")
    if key == "rule":
        return text in obs_metrics.RULES
    if key == "exit":
        return text.isdigit() or text == "other"
    if key == "le":
        return text == "+Inf" or NUMBER.fullmatch(text) is not None
    return CODE.fullmatch(text) is not None


class ExporterCase(unittest.TestCase):
    """Give each test a temp data dir, a temp release dir and a clock."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.home = root / "data"
        self.home.mkdir(mode=0o700)
        self.lib = root / "lib"
        self.lib.mkdir(mode=0o700)
        self.now = time.time()
        self.stats_runs = 0
        self.stats_answer: dict[str, object] | None = {}

    def run_stats(self) -> Mapping[str, object] | None:
        """Count one stats run and give the answer that the test set.

        Returns:
            The stats answer of the test. None stands for a failed run.
        """
        self.stats_runs += 1
        return self.stats_answer

    def exporter(self) -> obs_metrics.Exporter:
        """Make an exporter that starts at the test clock.

        Returns:
            An exporter that reads the temp folders.
        """
        return obs_metrics.Exporter(
            self.home,
            self.lib,
            stats_runner=self.run_stats,
            now=self.now,
        )

    def append(self, name: str, *records: Mapping[str, object]) -> None:
        """Add JSON lines to a log in the data dir.

        Args:
            name: The file name of the log.
            *records: The objects that become one line each.
        """
        with (self.home / name).open("a", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record) + "\n")

    def status(self, **fields: object) -> None:
        """Write status.json with the given fields.

        Args:
            **fields: The values of the heartbeat file.
        """
        (self.home / "status.json").write_text(json.dumps(fields))

    def fresh(self, at: float, pid: int = 4242, failed: int = 0) -> None:
        """Write the heartbeat of an idle poller.

        Args:
            at: The end time of the last pass.
            pid: The process id of the poller.
            failed: The count of failed sources of the last pass.
        """
        self.status(
            last_pass_at=at,
            alive_at=None,
            interval_s=60.0,
            pid=pid,
            failed=failed,
        )

    def install_line(self, at: float) -> None:
        """Add one install step line to install.log.

        Args:
            at: The time of the step.
        """
        line = {"event": "install_progress", "at": at}
        with (self.lib / "install.log").open("a", encoding="utf-8") as log:
            log.write(json.dumps(line) + "\n")

    def call(self, cmd: str, ms: float, **extra: object) -> dict[str, object]:
        """Make one call log record at the test clock.

        Args:
            cmd: The command name.
            ms: The run time in milliseconds.
            **extra: Other fields that replace or add to the record.

        Returns:
            The record.
        """
        return {"cmd": cmd, "exit": 0, "ms": ms, "at": self.now, **extra}

    def event(self, name: str, **extra: object) -> dict[str, object]:
        """Make one poller log record at the test clock.

        Args:
            name: The event name.
            **extra: Other fields of the record.

        Returns:
            The record.
        """
        return {"event": name, "at": self.now, **extra}

    def body(self, exporter: obs_metrics.Exporter, at: float) -> str:
        """Collect at a time and scrape at the same time.

        Args:
            exporter: The exporter of the test.
            at: The clock of the collect and the scrape.

        Returns:
            The metrics page.
        """
        exporter.collect(at)
        return exporter.scrape(at)

    def rule(
        self, exporter: obs_metrics.Exporter, at: float, code: str
    ) -> float | None:
        """Collect at a time and read the gauge of one alert rule.

        Args:
            exporter: The exporter of the test.
            at: The clock of the collect.
            code: The rule code.

        Returns:
            The value of the alert gauge, or None when it is absent.
        """
        body = self.body(exporter, at)
        return value(body, "muninn_alert_active", rule=code)

    def assert_fixed(self, body: str) -> None:
        """Check each name and label of a page against the fixed lists.

        Args:
            body: The text that a scrape returns.
        """
        names = obs_metrics.METRICS
        for line in body.splitlines():
            if line.startswith("#"):
                parts = line.split(" ")
                self.assertIn(parts[1], ("HELP", "TYPE"), line)
                self.assertIn(parts[2], names, line)
        for name, labels, _ in samples(body):
            base = name
            for suffix in SUFFIXES:
                if name.endswith(suffix) and name[: -len(suffix)] in names:
                    base = name[: -len(suffix)]
            self.assertIn(base, names, name)
            self.assertLessEqual(set(labels), obs_metrics.LABELS, name)
            for key, text in labels.items():
                self.assertTrue(allowed(key, text), f"{name} {key}={text}")
