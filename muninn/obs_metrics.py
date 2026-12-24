"""The content-free exporter of ADR 0035: numbers for Prometheus.

The exporter reads ``status.json``, the call and poller logs and
``install.log``. It runs ``stats`` at most one time a day, and only while
the poller is idle and no install runs. A scrape answers from memory.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import cast

from muninn import platform_io, store
from muninn.obs_metrics_logs import LogTail, newest_install, number
from muninn.obs_metrics_names import (
    CALL_EDGES,
    COMMANDS,
    DEFAULT_PORT,
    ERRORS,
    LABELS,
    METRICS,
    MISSES,
    PASS_EDGES,
    RULES,
)
from muninn.obs_metrics_page import (
    Hist,
    Labels,
    Row,
    count,
    dig,
    family,
    histogram,
    rating_rows,
    single,
    stats_rows,
)
from muninn.obs_metrics_recall import RecallUsage
from muninn.obs_metrics_rules import Facts, Rules
from muninn.obs_status import count_field, read_status

__all__ = [
    "COMMANDS",
    "DEFAULT_PORT",
    "ERRORS",
    "LABELS",
    "METRICS",
    "RULES",
    "Exporter",
    "run_stats",
    "stats_env",
]

type StatsRunner = Callable[[], Mapping[str, object] | None]

STATS_EVERY_S = 86400.0
STATS_TIMEOUT_S = 600
INSTALL_ACTIVE_S = 120.0
INSTALL_QUIET_S = 900.0
DEFAULT_INTERVAL_S = 60.0
# The poller counts as stale past this many intervals, as in doctor.
STALE_INTERVALS = 3
RETRIEVALS = ("search", "hook prompt")
ALERTS = "alerts.json"
UNKNOWN = float("inf")
# The same start as bin/muninn: the package folder goes first on the path.
_CHILD = """
import sys
sys.path.insert(0, sys.argv.pop(1))
from muninn.cli import main
raise SystemExit(main(sys.argv[1:]))
"""


def stats_env(env: Mapping[str, str], home: Path) -> dict[str, str]:
    """Make the environment of the daily ``stats`` run.

    Args:
        env: The environment of the exporter.
        home: The data dir.

    Returns:
        A new dict with ``env``, no call log and the data dir.
    """
    return {**env, "MUNINN_NO_CALLLOG": "1", "MUNINN_HOME": str(home)}


def run_stats(home: Path) -> Mapping[str, object] | None:
    """Run ``muninn stats`` of this code in a child process.

    Args:
        home: The data dir.

    Returns:
        The JSON object that the child prints, or None when the run fails.
    """
    root = str(Path(__file__).resolve().parents[1])
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-B", "-c", _CHILD, root, "stats"],
            env=stats_env(os.environ, home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=STATS_TIMEOUT_S,
        )
        if done.returncode != 0:
            return None
        answer = json.loads(done.stdout)
    except (subprocess.SubprocessError, OSError, ValueError):
        return None
    # json.loads gives Any. JSON object keys are always strings.
    return (
        cast("dict[str, object]", answer) if isinstance(answer, dict) else None
    )


def _labels(record: Mapping[str, object]) -> tuple[str, str, str]:
    """Map a call line to its fixed command, exit and error labels.

    Args:
        record: One call line.

    Returns:
        The ``cmd``, ``exit`` and ``error`` values.
    """
    cmd = record.get("cmd")
    code = count(record.get("exit"))
    error = record.get("error")
    if error is None:
        fault = ""
    else:
        fault = (
            error if isinstance(error, str) and error in ERRORS else "other"
        )
    return (
        cmd if isinstance(cmd, str) and cmd in COMMANDS else "other",
        "other" if code is None else str(code),
        fault,
    )


def _beat(
    status: Mapping[str, object], now: float
) -> tuple[float, float, float]:
    """Read the ages of the heartbeat.

    Args:
        status: The parsed ``status.json``.
        now: The time of the collect.

    Returns:
        The interval, the pass age and the alive age. An unknown age is
        ``inf``.
    """
    every = number(status.get("interval_s"))
    if every is None or every <= 0:
        every = DEFAULT_INTERVAL_S
    last, alive = (
        UNKNOWN if at is None else now - at
        for at in map(
            number, (status.get("last_pass_at"), status.get("alive_at"))
        )
    )
    return every, last, alive


class Exporter:
    """Keep the numbers of Muninn in memory and give them to a scrape."""

    def __init__(
        self,
        home: Path,
        lib: Path,
        *,
        stats_runner: StatsRunner,
        now: float,
    ) -> None:
        """Note the ends of the logs. Read and run nothing else.

        Args:
            home: The data dir.
            lib: The folder of ``install.log``.
            stats_runner: Gives the parsed ``stats`` answer, or None.
            now: The start time.
        """
        self.home = home
        self.lib = lib
        self.stats_runner = stats_runner
        self.call_log = LogTail(home / "calls.jsonl")
        self.poller_log = LogTail(home / "poller.log")
        self.rules = Rules()
        self.calls: dict[Labels, int] = {}
        self.durations: dict[Labels, Hist] = {}
        self.lookups: dict[Labels, int] = {}
        self.recall = RecallUsage()
        self.passes = Hist(PASS_EDGES)
        self.events = {"failed": 0, "crash": 0, "start": 0}
        self.stats: Mapping[str, object] = {}
        self.stats_at: float | None = None
        self.stats_s: float | None = None
        self.lock = threading.Lock()
        self.last_scrape = now
        self.page = "\n".join(family("muninn_exporter_up", "gauge", [((), 1)]))

    def scrape(self, now: float) -> str:
        """Note a scrape and give the page of the last collect.

        Args:
            now: The time of the scrape.

        Returns:
            The metrics page.
        """
        with self.lock:
            self.last_scrape = now
            return self.page + "\n"

    def _read_calls(self, now: float) -> None:
        """Count the new call lines.

        Args:
            now: The time of the collect, for a line with no ``at``.
        """
        for record in self.call_log.lines():
            self.recall.read(record)
            cmd, code, error = _labels(record)
            key = (("cmd", cmd), ("exit", code), ("error", error))
            self.calls[key] = self.calls.get(key, 0) + 1
            ms = number(record.get("ms"))
            if ms is not None and ms >= 0:
                hist = self.durations.setdefault(
                    (("cmd", cmd),), Hist(CALL_EDGES)
                )
                hist.observe(ms / 1000)
            if cmd in RETRIEVALS:
                for state in ("all", *MISSES):
                    if state == "all" or dig(record, "stages", state) == 1:
                        key = (("cmd", cmd), ("state", state))
                        self.lookups[key] = self.lookups.get(key, 0) + 1
            at = number(record.get("at"))
            # Learning is background work: count its errors, not its time.
            if record.get("learning"):
                ms = None
            self.rules.call(now if at is None else at, cmd, ms, error)

    def _read_poller(self, now: float) -> None:
        """Count the new poller events.

        Args:
            now: The time of the collect, for a line with no ``at``.
        """
        for record in self.poller_log.lines():
            name = record.get("event")
            if name == "pass":
                took = number(record.get("duration_s"))
                if took is not None:
                    self.passes.observe(took)
                if count_field(record, "failed"):
                    self.events["failed"] += 1
            elif name in ("crash", "start"):
                self.events[str(name)] += 1
            at = number(record.get("at"))
            self.rules.event(now if at is None else at, name)

    def _stats_due(
        self, now: float, beat: tuple[float, float, float], quiet: bool
    ) -> bool:
        """Tell if the daily ``stats`` run may start now.

        Args:
            now: The time of the collect.
            beat: The interval, the pass age and the alive age.
            quiet: True during an install and its quiet time.

        Returns:
            True when a day passed, the poller is idle and fresh, and no
            install runs.
        """
        if quiet or (
            self.stats_at is not None and now - self.stats_at < STATS_EVERY_S
        ):
            return False
        every, last, alive = beat
        limit = STALE_INTERVALS * every
        in_pass = alive < last and alive <= limit
        return not in_pass and min(last, alive) <= limit

    def _write_alerts(self, now: float, active: list[str]) -> None:
        """Write the active rule codes to ``alerts.json`` in place.

        Args:
            now: The time of the collect.
            active: The sorted active rule codes.
        """
        data = json.dumps({"at": now, "alerts": active}).encode()
        # A temp file would fail doctor's unexpected_files check, and
        # open_private refuses O_TRUNC, so cut the file after the write.
        fd = platform_io.open_private(
            self.home / ALERTS, os.O_WRONLY | os.O_CREAT
        )
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.truncate(len(data))

    def _run_stats(self, now: float) -> None:
        """Run ``stats`` and keep its answer and its run time.

        A failed run counts as the run of the day, so it does not repeat.

        Args:
            now: The time of the collect.
        """
        started = time.monotonic()
        answer = self.stats_runner()
        self.stats_s = time.monotonic() - started
        self.stats_at = now
        if answer is not None:
            self.stats = answer

    def collect(self, now: float) -> None:
        """Read the sources, run ``stats`` when due and evaluate the rules.

        Args:
            now: The clock of all ages and windows.
        """
        self._read_calls(now)
        self._read_poller(now)
        status = read_status(self.home)
        installed = newest_install(self.lib)
        since = UNKNOWN if installed is None else now - installed
        quiet = since <= INSTALL_QUIET_S
        beat = _beat(status, now)
        if self._stats_due(now, beat, quiet):
            self._run_stats(now)
        _, last, alive = beat
        pid = count(status.get("pid"))
        pending = dig(self.stats, "reread", "pending")
        seen = min(last, alive)
        with self.lock:
            last_scrape = self.last_scrape
        facts = Facts(
            poller_age=None if seen == UNKNOWN else seen,
            failed=count_field(status, "failed"),
            pid=pid,
            quiet=quiet,
            pending=count(pending) or 0,
            mismatches=count(self.stats.get("hash_mismatches")) or 0,
            last_scrape=last_scrape,
        )
        alerts = self.rules.evaluate(now, facts)
        self._write_alerts(now, sorted(c for c, on in alerts.items() if on))
        gauges: list[tuple[str, list[Row]]] = [
            ("poller_index_age_seconds", _known(last)),
            ("poller_pid", [] if pid is None else [((), pid)]),
            ("install_active", [((), int(since <= INSTALL_ACTIVE_S))]),
            ("install_last_timestamp_seconds", _known(installed)),
            ("reread_pending", single(pending)),
            ("start_ratings", rating_rows(status.get("start_ratings"))),
            *self._disk(),
            ("stats_run_seconds", _known(self.stats_s)),
            *(
                (f"stats_{name}", rows)
                for name, rows in stats_rows(self.stats)
            ),
        ]
        page = self._render(gauges, alerts)
        with self.lock:
            self.page = page

    def _disk(self) -> list[tuple[str, list[Row]]]:
        """Read the size of the store and the free space of the data dir.

        Returns:
            The rows of the two gauges. A missing value gives no row.
        """
        size: int | None = None
        free: int | None = None
        with contextlib.suppress(OSError):
            size = store.db_path(self.home).stat().st_size
        with contextlib.suppress(OSError):
            disk = os.statvfs(self.home)
            free = disk.f_bavail * disk.f_frsize
        return [
            ("store_bytes", _known(size)),
            ("disk_free_bytes", _known(free)),
        ]

    def _render(
        self,
        gauges: list[tuple[str, list[Row]]],
        alerts: Mapping[str, bool],
    ) -> str:
        """Write the metrics page from the values in memory.

        Args:
            gauges: The name without ``muninn_`` and the rows of each gauge.
            alerts: The state of each rule code.

        Returns:
            The page text without its last newline.
        """
        lines = [
            *family("muninn_calls_total", "counter", self.calls.items()),
            *histogram("muninn_call_duration_seconds", self.durations),
            *family(
                "muninn_retrieval_lookups_total",
                "counter",
                self.lookups.items(),
            ),
            *histogram(
                "muninn_poller_pass_duration_seconds", {(): self.passes}
            ),
            *self.recall.lines(),
        ]
        for name, key in (
            ("pass_failed", "failed"),
            ("crash", "crash"),
            ("restart", "start"),
        ):
            rows: list[Row] = [((), self.events[key])]
            lines += family(f"muninn_poller_{name}_total", "counter", rows)
        for name, rows in gauges:
            lines += family(f"muninn_{name}", "gauge", rows)
        lines += family(
            "muninn_alert_active",
            "gauge",
            [((("rule", code),), int(alerts[code])) for code in RULES],
        )
        lines += family("muninn_exporter_up", "gauge", [((), 1)])
        return "\n".join(lines)


def _known(found: float | None) -> list[Row]:
    """Make one sample with no labels when a value is known.

    Args:
        found: A value, or None or ``inf`` when it is not known.

    Returns:
        One row, or none.
    """
    return [] if found is None or found == UNKNOWN else [((), found)]
