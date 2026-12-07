"""Index freshness fields derived from the poller's status.json."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

# Larger ages are reported as unknown, which keeps the metadata bounded.
MAX_INDEX_AGE = 2**63 - 1
# status.json key the poller refreshes while a long pass runs, so a pass that
# outlasts the heartbeat window does not read as a dead poller.
ALIVE_AT = "alive_at"
# How far ahead of this clock an alive stamp may be before it is not trusted:
# a stamp from the future would otherwise make a dead poller look alive until
# the clock caught up.
CLOCK_SKEW_S = 5


def seconds_since(
    stamp: object, *, future_ok: bool = True, now: float | None = None
) -> int | None:
    """Return whole seconds since ``stamp``, or None if it is unusable.

    Args:
        stamp: A Unix time from status.json.
        future_ok: Clamp a stamp from the future to zero seconds ago; when
            false, a stamp more than ``CLOCK_SKEW_S`` ahead is unusable.
        now: The clock to measure from; None means the current time.

    Returns:
        The age, or None for a non-number, inf, nan or untrusted stamp.
    """
    if not isinstance(stamp, (int, float)):
        return None
    try:
        age = (time.time() if now is None else now) - stamp
        if age < -CLOCK_SKEW_S and not future_ok:
            return None
        return max(0, int(age))
    except (OverflowError, ValueError):  # inf or nan in a hand-edited file
        return None


def _unknown() -> dict[str, Any]:
    """Return the fields for an index whose age cannot be established."""
    return {"index_age_s": None, "poller": "stale"}


def heartbeat(
    status: Mapping[str, Any], now: float | None = None
) -> tuple[int | None, int | None, float]:
    """Return the ages and the interval of the poller heartbeat.

    Args:
        status: Parsed status.json.
        now: The clock to measure from; None means the current time.

    Returns:
        The age of the last finished pass, the age of a trusted
        ``alive_at`` stamp and the poller interval. An unknown age is None.
        An ``alive_at`` stamp from the future is not trusted.
    """
    age = seconds_since(status.get("last_pass_at"), now=now)
    if age is not None and age > MAX_INDEX_AGE:
        age = None
    every = status.get("interval_s")
    every = every if isinstance(every, (int, float)) and every > 0 else 60
    alive = seconds_since(status.get(ALIVE_AT), future_ok=False, now=now)
    return age, alive, float(every)


def poller_age(
    status: Mapping[str, Any], now: float | None = None
) -> int | None:
    """Return the age that decides if the poller is alive.

    Args:
        status: Parsed status.json.
        now: The clock to measure from; None means the current time.

    Returns:
        The newer of the last finished pass and the ``alive_at`` stamp, or
        None when the pass age is unknown.
    """
    age, alive, _ = heartbeat(status, now)
    if age is None:
        return None
    return age if alive is None else min(age, alive)


def freshness(
    status: Mapping[str, Any] | None, now: float | None = None
) -> dict[str, Any]:
    """Return index_age_s and poller ok|stale from a parsed status.json.

    Args:
        status: Parsed status.json, or None when the caller has none.
        now: The clock to measure from; None means the current time.

    Returns:
        An empty dict without a status; otherwise the two fields, with the
        poller "stale" whenever the age is unknown or over three intervals.
        The age that counts for the poller is the newer of the last finished
        pass and the ``alive_at`` stamp a running pass refreshes;
        ``index_age_s`` is always the age of the last finished pass.
    """
    if status is None:
        return {}
    age, _, every = heartbeat(status, now)
    seen = poller_age(status, now)
    if age is None or seen is None:
        return _unknown()
    return {
        "index_age_s": age,
        "poller": "ok" if seen <= 3 * every else "stale",
    }
