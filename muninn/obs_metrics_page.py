"""The Prometheus text of the exporter: samples, histograms and stats gauges.

Each label value that reaches this module is a fixed name or a code. A
``stats`` key that is not a code, or a value that is not a count, gives no
sample.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import cast

from muninn.obs_metrics_names import is_code

__all__ = [
    "Hist",
    "Labels",
    "Row",
    "count",
    "dig",
    "family",
    "histogram",
    "rating_rows",
    "single",
    "stats_rows",
]

type Labels = tuple[tuple[str, str], ...]
type Value = int | float
type Row = tuple[Labels, Value]

RATING_STATES = ("useful", "noise", "uncertain", "unassessed")


class Hist:
    """A Prometheus histogram with cumulative buckets."""

    def __init__(self, edges: tuple[float, ...]) -> None:
        """Start with no observations.

        Args:
            edges: The upper edges of the buckets, without ``+Inf``.
        """
        self.edges = edges
        self.buckets = [0] * len(edges)
        self.count = 0
        self.total = 0.0

    def observe(self, found: float) -> None:
        """Add one observation.

        Args:
            found: The observed value.
        """
        self.count += 1
        self.total += found
        for index, edge in enumerate(self.edges):
            if found <= edge:
                self.buckets[index] += 1


def _text(found: Value) -> str:
    """Write a sample value. A count stays a whole number.

    Args:
        found: The value.

    Returns:
        The text of the value.
    """
    return str(found) if isinstance(found, int) else repr(float(found))


def _labels(labels: Labels) -> str:
    """Write a label set in its order, with no trailing comma.

    Args:
        labels: The label names and values.

    Returns:
        The label text in braces, or no text for no labels.
    """
    if not labels:
        return ""
    return "{" + ",".join(f'{key}="{text}"' for key, text in labels) + "}"


def family(name: str, kind: str, rows: Iterable[Row]) -> list[str]:
    """Write the lines of one metric.

    Args:
        name: The metric name.
        kind: The Prometheus type, such as ``counter`` or ``gauge``.
        rows: The labels and the value of each sample.

    Returns:
        The type line and one line for each sample, or no lines for no
        samples.
    """
    body = [
        f"{name}{_labels(labels)} {_text(found)}" for labels, found in rows
    ]
    return [f"# TYPE {name} {kind}", *body] if body else []


def histogram(name: str, hists: Mapping[Labels, Hist]) -> list[str]:
    """Write the lines of one histogram metric.

    Args:
        name: The metric name.
        hists: The histogram of each label set.

    Returns:
        The type line, the buckets, the sum and the count of each label set.
    """
    lines: list[str] = []
    for labels, hist in hists.items():
        edges = [repr(edge) for edge in hist.edges]
        for edge, found in zip(edges, hist.buckets, strict=True):
            lines.append(
                f"{name}_bucket{_labels((*labels, ('le', edge)))} {found}"
            )
        lines.append(
            f"{name}_bucket{_labels((*labels, ('le', '+Inf')))} {hist.count}"
        )
        lines.append(f"{name}_sum{_labels(labels)} {_text(hist.total)}")
        lines.append(f"{name}_count{_labels(labels)} {hist.count}")
    return [f"# TYPE {name} histogram", *lines] if lines else []


def count(found: object) -> int | None:
    """Return a value when it is a count.

    Args:
        found: A value from ``stats``.

    Returns:
        The count, or None for a bool, a negative number or a non-int.
    """
    if isinstance(found, bool) or not isinstance(found, int) or found < 0:
        return None
    return found


def dig(answer: object, *keys: str) -> object:
    """Follow keys into nested objects.

    Args:
        answer: The parsed ``stats`` answer.
        *keys: The keys from the top down.

    Returns:
        The value, or None when a key or an object is missing.
    """
    found: object = answer
    for key in keys:
        if not isinstance(found, dict):
            return None
        found = cast("dict[str, object]", found).get(key)
    return found


def _table(label: str, table: object) -> list[Row]:
    """Make one sample for each code key of a table of counts.

    Args:
        label: The label name of the keys.
        table: A JSON object of counts.

    Returns:
        The rows of the keys that are codes and have counts.
    """
    if not isinstance(table, dict):
        return []
    rows: list[Row] = []
    for key, found in cast("dict[str, object]", table).items():
        number = count(found)
        if is_code(key) and number is not None:
            rows.append((((label, key),), number))
    return rows


def single(found: object) -> list[Row]:
    """Make one sample with no labels when a value is a count.

    Args:
        found: A value from ``stats``.

    Returns:
        One row, or none.
    """
    number = count(found)
    return [] if number is None else [((), number)]


def rating_rows(part: object) -> list[Row]:
    """Make one sample for each provider and each rating state.

    Args:
        part: A ``start_ratings`` value with ``by_provider`` and
            ``unresolved_by_provider``.

    Returns:
        The rows of the providers that are codes. The items of unresolved
        sessions have the state ``unresolved``.
    """
    rows: list[Row] = []
    table = dig(part, "by_provider")
    if isinstance(table, dict):
        for provider, states in cast("dict[str, object]", table).items():
            if not is_code(provider) or not isinstance(states, dict):
                continue
            for state in RATING_STATES:
                number = count(cast("dict[str, object]", states).get(state))
                if number is not None:
                    labels = (("provider", provider), ("state", state))
                    rows.append((labels, number))
    lost = _table("provider", dig(part, "unresolved_by_provider"))
    rows += [((*labels, ("state", "unresolved")), n) for labels, n in lost]
    return rows


def _sessions(answer: Mapping[str, object]) -> list[Row]:
    """Make the samples of the AI sessions with and without lookups.

    Args:
        answer: The parsed ``stats`` answer.

    Returns:
        The rows of the two states that have counts.
    """
    rows: list[Row] = []
    for state in ("with_lookups", "without_lookups"):
        number = count(dig(answer, "ai_commands", "sessions_" + state))
        if number is not None:
            rows.append(((("state", state),), number))
    return rows


def stats_rows(
    answer: Mapping[str, object],
) -> list[tuple[str, list[Row]]]:
    """Make the ``muninn_stats_`` gauges of one ``stats`` answer.

    Args:
        answer: The parsed ``stats`` answer.

    Returns:
        The name and the rows of each gauge.
    """
    return [
        ("events", _table("event", answer.get("events"))),
        ("knowledge", _table("state", answer.get("knowledge"))),
        ("tombstones", _table("state", answer.get("tombstones"))),
        ("distinct_texts", single(answer.get("distinct_texts"))),
        ("raw_lines", single(answer.get("raw_lines"))),
        ("hash_mismatches", single(answer.get("hash_mismatches"))),
        ("marker_texts", single(dig(answer, "flags", "marker"))),
        (
            "start_ratings",
            rating_rows(answer.get("start_ratings")),
        ),
        ("ai_command_sessions", _sessions(answer)),
        (
            "review_requests",
            _table("state", dig(answer, "review", "requests_by_state")),
        ),
    ]
