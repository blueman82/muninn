"""The fixed names of the exporter: metrics, labels, commands and codes.

Each name and label value of the metrics page comes from these lists.
Or it is a short code. Thus the page cannot hold free text (ADR 0004).
"""

from __future__ import annotations

import re

from muninn.cli_hook_contract import HOOK_EVENTS

__all__ = [
    "CALL_EDGES",
    "COMMANDS",
    "DEFAULT_PORT",
    "ERRORS",
    "LABELS",
    "LOOPBACK",
    "METRICS",
    "MISSES",
    "PASS_EDGES",
    "RULES",
    "is_code",
]

DEFAULT_PORT = 9479
# The only address that the exporter listens on (ADR 0035).
LOOPBACK = "127.0.0.1"

LABELS = frozenset(
    {"cmd", "exit", "error", "provider", "state", "event", "rule", "le"}
)

RULES = (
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
)

_TOP = (
    "search",
    "open",
    "sessions",
    "session",
    "quote-check",
    "erase",
    "scrub",
    "tool-output",
    "ingest",
    "serve",
    "stats",
    "origins",
    "compact",
    "doctor",
    "rebuild",
    "export",
    "import",
    "know",
    "learn",
    "hook",
    "metrics",
)

COMMANDS = frozenset(
    {
        *_TOP,
        *(f"hook {event}" for event in HOOK_EVENTS),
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

# The miss flags that ``search`` and the prompt hook write into ``stages``.
MISSES = ("miss_noterms", "miss_zero", "miss_outside", "miss_floor")

# 4.9 and 5.5 frame the reader busy timeout of 5000 ms, so lock waits form
# their own band.
CALL_EDGES = (0.005, 0.025, 0.1, 0.25, 1.0, 2.5, 4.9, 5.5, 10.0, 30.0, 120.0)
# A usual pass takes about a second. A re-read after an install takes an
# hour or more.
PASS_EDGES = (1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 300.0, 1800.0, 3600.0)

_STATS = (
    "events",
    "knowledge",
    "tombstones",
    "distinct_texts",
    "raw_lines",
    "hash_mismatches",
    "marker_texts",
    "start_ratings",
    "ai_command_sessions",
    "review_requests",
)

METRICS = frozenset(
    {
        "muninn_calls_total",
        "muninn_call_duration_seconds",
        "muninn_retrieval_lookups_total",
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
        *(f"muninn_stats_{name}" for name in _STATS),
        "muninn_alert_active",
        "muninn_exporter_up",
        "muninn_start_ratings",
        "muninn_recall_prompts_total",
        "muninn_recall_usage_total",
    }
)

_CODE = re.compile(r"[a-z0-9_]{1,40}")


def is_code(text: object) -> bool:
    """Tell if a value is a short code that can be a label value.

    Args:
        text: A key or a value from a log or from ``stats``.

    Returns:
        True for a text of 1 to 40 lowercase letters, digits or ``_``.
    """
    return isinstance(text, str) and _CODE.fullmatch(text) is not None
