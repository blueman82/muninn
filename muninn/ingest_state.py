"""Resume state of one source: pending calls, cells and fork prefix."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TypedDict, cast

from muninn import classify

type CallPair = tuple[str, str | None]  # (originating call id, tool name)


class _SavedState(TypedDict, total=False):
    """The JSON that `_dump_state` writes and `_load_state` reads back."""

    cwd: str | None
    calls: dict[str, list[str | None]]
    cells: dict[str, list[str | None]]
    prefix_open: bool
    muninn: list[str]
    pending: dict[str, int]


@dataclass
class Extra:
    """Resume fields that belong to ingest, not to classify."""

    prefix_open: bool
    muninn: set[str]  # call ids of muninn calls still awaiting their output


def _pairs(raw: Mapping[str, list[str | None]]) -> dict[str, CallPair]:
    """Rebuild classify's (origin, tool) pairs from their JSON arrays."""
    # JSON has no tuple type: _dump_state wrote each pair as a 2-element
    # array, which classify expects back as a tuple.
    return {k: cast(CallPair, tuple(v)) for k, v in raw.items()}


def load_state(
    saved: str | None, info: classify.ThreadInfo
) -> tuple[classify.CodexState, dict[str, int], Extra]:
    """Rebuild the classify state, the pending-call map and ingest's own.

    Returns:
        (classify state, call id to event id of unlinked tool calls, extra
        resume fields).
    """
    data: _SavedState = json.loads(saved) if saved else {}
    state = classify.CodexState(
        cwd=data.get("cwd"),
        replay_before=info.replay_before,
        thread_class=info.thread_class,
        calls=_pairs(data.get("calls", {})),
        cells=_pairs(data.get("cells", {})),
    )
    extra = Extra(
        prefix_open=data.get("prefix_open", True),
        muninn=set(data.get("muninn", ())),
    )
    return state, data.get("pending", {}), extra


def dump_state(
    state: classify.CodexState, pending: dict[str, int], extra: Extra
) -> str:
    """Return the JSON a later append pass needs to resume this source.

    Linked entries are pruned: a call id stays only while classify can
    still route an output to it, which bounds the state's growth on a long
    transcript.
    """
    live = {origin for origin, _ in state.calls.values()}
    live |= {origin for origin, _ in state.cells.values()}
    return json.dumps(
        {
            "cwd": state.cwd,
            "thread_class": state.thread_class,
            "replay_before": state.replay_before,
            "calls": state.calls,
            "cells": state.cells,
            "pending": {c: e for c, e in pending.items() if c in live},
            "prefix_open": extra.prefix_open,
            "muninn": sorted(extra.muninn & set(state.calls)),
        },
        sort_keys=True,
    )
