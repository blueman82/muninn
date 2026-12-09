"""The active alert codes of ``alerts.json`` for the hooks and doctor.

The exporter writes ``alerts.json`` (ADR 0035). The file ``monitoring.on``
in the data dir turns monitoring on. The hooks and doctor read the codes
here, so they show the same codes.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import cast

from muninn.obs_metrics_names import RULES
from muninn.platform_io import open_regular

__all__ = [
    "ALERTS",
    "MONITORING_ON",
    "alert_codes",
    "monitor_alerts_check",
    "monitoring_on",
]

ALERTS = "alerts.json"
MONITORING_ON = "monitoring.on"
STALE = "monitor_stale"
# The exporter writes the file each minute, so 5 min means it is down.
STALE_AFTER_S = 300.0
# The exporter writes a few hundred bytes. A larger file is broken.
MAX_BYTES = 4096


def monitoring_on(home: Path) -> bool:
    """Tell whether the marker file ``monitoring.on`` exists.

    Args:
        home: The data dir.

    Returns:
        True when monitoring is on.
    """
    return (home / MONITORING_ON).exists()


def _read_alerts(home: Path, now: float) -> tuple[str, ...] | None:
    """Read the active codes of ``alerts.json``.

    A stale file gives only ``monitor_stale``, because its codes can be old.
    The codes keep the order of ``RULES`` and drop unknown values.

    Args:
        home: The data dir.
        now: The current time.

    Returns:
        The codes, or None when the file is missing, a link or broken.
    """
    try:
        with open_regular(home / ALERTS) as handle:
            raw = handle.read(MAX_BYTES + 1)
        data: object = json.loads(raw) if len(raw) <= MAX_BYTES else None
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    body = cast("dict[str, object]", data)
    at, alerts = body.get("at"), body.get("alerts")
    if (
        isinstance(at, bool)
        or not isinstance(at, int | float)
        or not isinstance(alerts, list)
    ):
        return None
    try:
        written = float(at)
    except OverflowError:
        written = math.inf
    if not math.isfinite(written):
        return None
    if now - written > STALE_AFTER_S:
        return (STALE,)
    return tuple(code for code in RULES if code in alerts)


def alert_codes(home: Path) -> tuple[str, ...]:
    """Give the codes that the hooks show.

    Args:
        home: The data dir.

    Returns:
        The active codes. Monitoring off or a broken file gives none.
    """
    if not monitoring_on(home):
        return ()
    return _read_alerts(home, time.time()) or ()


def monitor_alerts_check(home: Path) -> tuple[str, bool | None, str, str]:
    """Report the active alert codes as a doctor check.

    Args:
        home: The data dir.

    Returns:
        The check name, the ``ok`` value, the detail and the level ``warn``.
    """
    if not monitoring_on(home):
        return ("monitor_alerts", True, "off", "warn")
    codes = _read_alerts(home, time.time())
    if codes is None:
        return ("monitor_alerts", None, "alerts_unreadable", "warn")
    return ("monitor_alerts", not codes, ",".join(codes), "warn")
