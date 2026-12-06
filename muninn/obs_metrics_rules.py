"""The alert rules of the exporter, with their windows in memory.

Each limit comes from the measurements in ADR 0035. A rule marked "no
install" is off while an install runs and for a quiet time after it.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

__all__ = ["Facts", "Rules"]

# A crash, a failed read or a restart keeps its rule on this long.
EVENT_WINDOW_S = 900.0
HOOK_WINDOW_S = 900.0
SEARCH_WINDOW_S = 1800.0
# doctor's heartbeat check allows 3 intervals of 60 s.
STALE_AGE_S = 180.0
STALE_FOR_S = 300.0
SCRAPE_GAP_S = 300.0
# A p95 of fewer calls says little.
MIN_CALLS = 20
PROMPT_LIMIT_MS = 200.0
START_LIMIT_MS = 1000.0
SEARCH_LIMIT_MS = 4000.0
# The reader busy timeout is 5000 ms; a lookup this slow waited for a lock.
WAIT_MS = 4900.0
WAIT_SHARE = 0.01
PROMPT = "hook prompt"
START = "hook session-start"
SEARCH = "search"
LOOKUPS = frozenset({"search", "open", "session", "sessions", "quote-check"})
WATCHED = LOOKUPS | {PROMPT, START}


@dataclass(frozen=True)
class Facts:
    """The values of one collect that the rules read.

    Attributes:
        poller_age: Seconds since the newer of the last pass and the alive
            stamp, or None when not known.
        failed: The failed sources of the last pass.
        pid: The poller process id, or None.
        quiet: True during an install and its quiet time.
        pending: The re-read count of the last ``stats`` run.
        mismatches: The hash mismatches of the last ``stats`` run.
        last_scrape: The time of the last scrape.
    """

    poller_age: float | None
    failed: int
    pid: int | None
    quiet: bool
    pending: int
    mismatches: int
    last_scrape: float


def _p95(values: list[float]) -> float | None:
    """Return the 95th percentile of enough values.

    Args:
        values: The run times in milliseconds.

    Returns:
        The p95, or None for fewer than ``MIN_CALLS`` values.
    """
    if len(values) < MIN_CALLS:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]


def _above(values: list[float], limit: float) -> bool:
    """Tell if the p95 of enough values is above a limit.

    Args:
        values: The run times in milliseconds.
        limit: The limit in milliseconds.

    Returns:
        True when the p95 is known and above the limit.
    """
    p95 = _p95(values)
    return p95 is not None and p95 > limit


class Rules:
    """Keep the windows of the rules and evaluate them at each collect."""

    def __init__(self) -> None:
        """Start with empty windows."""
        self.calls: deque[tuple[float, str, float]] = deque()
        self.last_crash: float | None = None
        self.last_busy: float | None = None
        self.last_restart: float | None = None
        self.pid: int | None = None
        self.stale_since: float | None = None

    def call(self, at: float, cmd: str, ms: float | None, error: str) -> None:
        """Note one call line.

        Args:
            at: The time of the line.
            cmd: The command label.
            ms: The run time in milliseconds, or None.
            error: The error label.
        """
        if error == "store_unavailable":
            self.last_busy = max(at, self.last_busy or at)
        if cmd in WATCHED and ms is not None:
            self.calls.append((at, cmd, ms))

    def event(self, at: float, name: object) -> None:
        """Note one poller event.

        Args:
            at: The time of the event.
            name: The event name.
        """
        if name == "crash":
            self.last_crash = max(at, self.last_crash or at)
        elif name == "start":
            self.last_restart = max(at, self.last_restart or at)

    def _heartbeat(self, now: float, facts: Facts) -> bool:
        """Follow the poller age and the pid, and tell if it is stale.

        Args:
            now: The time of the collect.
            facts: The values of the collect.

        Returns:
            True when the poller was stale for ``STALE_FOR_S``.
        """
        if facts.pid is not None:
            if self.pid is not None and facts.pid != self.pid:
                self.last_restart = now
            self.pid = facts.pid
        age = facts.poller_age
        if age is not None and age <= STALE_AGE_S:
            self.stale_since = None
            return False
        if self.stale_since is None:
            self.stale_since = now
        return now - self.stale_since >= STALE_FOR_S

    def _window(
        self, now: float, span: float, cmds: frozenset[str]
    ) -> list[float]:
        """Give the run times of some commands in a window.

        Args:
            now: The time of the collect.
            span: The length of the window in seconds.
            cmds: The commands to keep.

        Returns:
            The run times in milliseconds.
        """
        return [
            ms
            for at, cmd, ms in self.calls
            if cmd in cmds and now - at <= span
        ]

    def evaluate(self, now: float, facts: Facts) -> dict[str, bool]:
        """Evaluate each rule.

        Args:
            now: The time of the collect.
            facts: The values of the collect.

        Returns:
            The state of each rule code.
        """
        while self.calls and now - self.calls[0][0] > SEARCH_WINDOW_S:
            self.calls.popleft()
        stale = self._heartbeat(now, facts)
        calm = not facts.quiet
        steady = calm and facts.pending == 0
        lookups = self._window(now, HOOK_WINDOW_S, LOOKUPS)
        waits = sum(1 for ms in lookups if ms >= WAIT_MS)
        prompts = self._window(now, HOOK_WINDOW_S, frozenset({PROMPT}))
        starts = self._window(now, HOOK_WINDOW_S, frozenset({START}))
        searches = self._window(now, SEARCH_WINDOW_S, frozenset({SEARCH}))

        def recent(at: float | None) -> bool:
            return at is not None and now - at <= EVENT_WINDOW_S

        return {
            "poller_stale": stale and calm,
            "poller_crash": recent(self.last_crash),
            "reads_failing": recent(self.last_busy) and steady,
            "pass_failed": facts.failed > 0 and steady,
            "poller_restart": recent(self.last_restart) and calm,
            "hash_mismatch": facts.mismatches > 0,
            "hook_slow": _above(prompts, PROMPT_LIMIT_MS)
            or _above(starts, START_LIMIT_MS),
            "reads_waiting": calm
            and len(lookups) >= MIN_CALLS
            and waits > WAIT_SHARE * len(lookups),
            "search_slow": calm and _above(searches, SEARCH_LIMIT_MS),
            "exporter_down": now - facts.last_scrape > SCRAPE_GAP_S,
        }
