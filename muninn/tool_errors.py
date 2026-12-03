"""Linking tool calls to their outputs, and building the output events.

Muninn keeps the whole output of each tool call. It keeps no output of a call
that runs muninn, and no output with a Muninn marker, so the store never
feeds on its own answers.
"""

from __future__ import annotations

import json
import re

from muninn.event_model import (
    FLAG_MARKER,
    FLAG_MARKERS,
    CodexState,
    EventRec,
    Origin,
    non_empty_str,
)

# Tools that only poll or control other work: their calls carry no content,
# so Muninn stores no call event for them. Their outputs are kept.
WAIT_TOOLS = frozenset(
    {"wait", "wait_agent", "list_agents", "interrupt_agent", "sleep"}
)
# The command word muninn (or a path to it, after env assignments) at a command
# position, or ``python -m muninn``. A muninn call reads the store, so its
# output must not be stored back. The env-assignment run is bounded and
# possessive so hostile input cannot make it backtrack.
MUNINN_CALL = re.compile(
    r"(?:^|[;&|(`'\"]|\$\()[ \t]*(?:\w+=\S{0,256}+[ \t]+)*"
    r"(?:[^\s;&|()`'\"]*/)?muninn(?![\w./:-])|\s-m\s+muninn\b",
    re.M,
)
EXIT_CODE = re.compile(
    r"^(?:Process exited with code|Exit code:?) (-?\d+)"
    r"|\bexit_code\"?\s*[=:]\s*(-?\d+)",
    re.M,
)
_RUNNING = re.compile(r"Script running with cell ID (\S+)")
_SESSION = re.compile(r"Process running with session ID (\S+)")
_EXITED = re.compile(r"^Process exited with code", re.M)
STDIN_TOOL = "write_stdin"
_SESSION_KEY = "session:"


def _cell(body: str) -> str | None:
    """Return the ``cell_id`` of a JSON tool body, or None if unreadable."""
    try:
        return non_empty_str(json.loads(body).get("cell_id"))
    except (ValueError, AttributeError, RecursionError):
        return None


def _session(body: str) -> str | None:
    """Return the process session id of a JSON ``write_stdin`` body."""
    try:
        value = json.loads(body).get("session_id")
    except (ValueError, AttributeError, RecursionError):
        return None
    return None if value is None else str(value)


def register_call(
    state: CodexState | None, call_id: str | None, name: str, body: str
) -> int:
    """Remember a call so its output can be linked later.

    Mutates ``state``: stores the call in ``state.calls``. A ``wait``
    continuation moves its exec cell entry from ``state.cells`` into
    ``state.calls``. A ``write_stdin`` call links to the exec call that
    started its process.

    Args:
        state: Per-source state; None skips linking.
        call_id: Provider call id, if the record has one.
        name: Tool name.
        body: Serialised call arguments.

    Returns:
        The event flags for the call: ``FLAG_MARKER`` when it invokes muninn.
    """
    muninn = MUNINN_CALL.search(body) is not None
    if state is not None and call_id:
        if name == "wait":  # an exec cell continuation: the exec call owns it
            cell = _cell(body)
            state.calls[call_id] = (
                state.cells.pop(cell)
                if cell in state.cells
                else (call_id, name)
            )
        elif name == STDIN_TOOL and not muninn:
            owner = state.cells.get(_SESSION_KEY + (_session(body) or ""))
            state.calls[call_id] = (
                (owner[0], name) if owner else (call_id, name)
            )
        else:
            state.calls[call_id] = (call_id, None if muninn else name)
    return FLAG_MARKER if muninn else 0


def _follow(
    state: CodexState, text: str, origin_call: str, tool: str | None
) -> None:
    """Note a process that still runs, or forget one that has ended."""
    running = _RUNNING.match(text)
    if running:
        # Later wait(cell_id) outputs belong to the same originating call.
        state.cells[running.group(1)] = (origin_call, tool)
    session = _SESSION.search(text)
    if session:
        key = _SESSION_KEY + session.group(1)
        owner = state.cells.get(key)
        state.cells[key] = owner or (origin_call, tool)
    elif _EXITED.search(text):
        for key in [k for k in state.cells if k.startswith(_SESSION_KEY)]:
            if state.cells[key][0] == origin_call:
                del state.cells[key]


def tool_output(
    state: CodexState | None,
    call_id: str | None,
    text: str,
    origin: Origin,
) -> list[EventRec]:
    """Build a ``tool_output`` event for the output of a tool call.

    Mutates ``state``: always consumes the pending ``state.calls`` entry for
    ``call_id``, and records the process of an output that says it still
    runs.

    Args:
        state: Per-source state holding the pending calls.
        call_id: Id of the call this output answers.
        text: The whole tool output.
        origin: Position of the output record.

    Returns:
        One event with the whole text. The list is empty for an empty
        output, an output of a muninn call and an output with a Muninn marker.
        An output of an unknown call has no tag.
    """
    known = state.calls.pop(call_id, None) if state and call_id else None
    origin_call, tool = known if known else (None, None)
    if state is not None and origin_call:
        _follow(state, text, origin_call, tool)
    if (known and tool is None) or not text:
        return []
    if any(m in text for m in FLAG_MARKERS):
        return []  # an envelope or an answer of muninn, never stored
    return [
        EventRec(
            origin.line,
            origin.part,
            origin.seq,
            origin.ts,
            "user",
            "tool_output",
            tool,
            0,
            text,
            origin_call,
        )
    ]
