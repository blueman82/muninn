"""Human-facing hook status that accompanies the untrusted memory block."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from typing import cast

from muninn import store
from muninn.hook_banner import Item
from muninn.hook_frame import frame
from muninn.knowledge_models import KnowledgeContext


def learning_status() -> str:
    """Render the fixed notice shown while learning is off."""
    return (
        "Muninn learning is off. Run muninn learn on to turn it on, "
        "or muninn doctor --pretty to check."
    )


def status_line(trace: Mapping[str, object]) -> str:
    """Count loaded SessionStart context or report a hook error.

    Args:
        trace: Content-free result of building the context.

    Returns:
        The status line.
    """
    if "error" in trace:
        return f"muninn: memory unavailable ({trace['error']})"
    shown = len(cast("list[str]", trace.get("knowledge_ids", [])))
    if not shown:
        status = (
            "knowledge omitted by byte limit"
            if trace.get("knowledge_omitted")
            else "no eligible knowledge displayed"
        )
        return f"muninn: memory loaded ({status})"
    return (
        f"muninn: the AI got {shown} of {trace['knowledge_total']} memories."
        " To see them: muninn know context"
    )


def alert_line(codes: Sequence[str]) -> str:
    """Render the active alert codes for the human.

    Args:
        codes: The rule codes from ``obs_alerts``. They hold no text.

    Returns:
        The line, for example ``muninn alerts: poller_stale``.
    """
    return "muninn alerts: " + ", ".join(codes)


def start_trace(
    shown: list[Item], context: KnowledgeContext, trace: dict[str, object]
) -> None:
    """Record the shown memory codes and the total of a session-start block.

    Args:
        shown: The memories the block shows, in order.
        context: Every eligible memory the block was cut from.
        trace: Receives ``knowledge_ids``, ``knowledge_omitted`` and the
            ``knowledge_total`` for the human status message.
    """
    total = len(context.notes) + len(context.guides)
    trace["knowledge_ids"] = [item.ident for item in shown]
    trace["knowledge_omitted"] = context.truncated or len(shown) < total
    trace["knowledge_total"] = total


def printable(text: str) -> str:
    """Replace control characters so stored text cannot drive a terminal."""
    return "".join(c if c.isprintable() else " " for c in text)


def failure_notice(code: str) -> str:
    """The block a provider sees when the store cannot be read."""
    label = (
        "context unavailable. The exact detail is not recorded"
        if code == "context_unavailable"
        else (
            "learning policy unavailable"
            if code == "review_policy_required"
            else "store unavailable"
        )
    )
    return frame(' kind="notice"', [f"muninn: {label} ({code})"])


def store_reason(message: str) -> str:
    """Map exact known store failures without exposing arbitrary text."""
    known = {
        "cutover_required": "cutover_required",
        store.OLD_STORE_TEXT: "cutover_required",
        "upgrade_busy": "upgrade_busy",
        "store access control is unsafe or absent": "store_access_refused",
        "cannot read the store (SQLITE_CANTOPEN)": "store_open_failed",
        "cannot read the store (SQLITE_NOTADB)": "store_corrupt",
        "cannot read the store (SQLITE_CORRUPT)": "store_corrupt",
        "cannot read the store (SQLITE_IOERR)": "store_read_failed",
    }
    return known.get(message, "store_detail_unknown")


def scope_label(conn: sqlite3.Connection, ids: list[int], cwd: str) -> str:
    """Name the scope: its stored label, else the last path component."""
    row = conn.execute(
        "SELECT label FROM scope WHERE kind != 'global' AND id IN"
        f" ({','.join('?' * len(ids))}) LIMIT 1",
        ids,
    ).fetchone()
    # Not Path.name: a trailing slash must give the whole cwd.
    return row[0] if row else cwd.rpartition("/")[2] or cwd
