"""The ``muninn hook`` command: the provider-facing entry point.

A hook must never fail its provider, so everything here is fail-open and the
exit code is always 0; exit 2 would even block a prompt.
"""

from __future__ import annotations

import contextlib
import json
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from muninn import hook, hook_cursor, hook_learn, obs, store
from muninn.cli_hook_contract import PROVIDERS
from muninn.obs_log import fits_line, session_tag

__all__ = ["HOOKS", "hook_main"]

type HookRunner = Callable[..., dict[str, Any]]


def _session_start(
    payload: object,
    provider: str,
    env: Mapping[str, str],
    *,
    trace: dict[str, object] | None = None,
) -> dict[str, object]:
    """Refresh verified start events using the native context envelope."""
    trace = {} if trace is None else trace
    if provider == "cursor":
        cwd = hook_cursor.refresh_start(payload, provider, env, trace=trace)
        if cwd is None:
            return {}
        env = {**env, "CURSOR_PROJECT_DIR": cwd}
    elif not hook_learn.valid_event(
        provider, "session-start", hook.as_payload(payload)
    ):
        trace["skipped"] = "native_event_unavailable"
        return {}
    out = hook.session_start(payload, provider, env, trace=trace)
    if provider == "cursor" and out:
        specific = hook.as_payload(out["hookSpecificOutput"])
        return {"additional_context": specific["additionalContext"]}
    return out


def _session_end(
    payload: object,
    provider: str,
    env: Mapping[str, str],
    *,
    trace: dict[str, object] | None = None,
) -> dict[str, object]:
    """Capture the committed end prefix using an empty native envelope."""
    trace = {} if trace is None else trace
    if provider == "cursor":
        return hook_cursor.session_end(payload, provider, env, trace=trace)
    hook_learn.capture_event(payload, provider, "session-end", env, trace)
    return {}


def _pre_compact(
    payload: object,
    provider: str,
    env: Mapping[str, str],
    *,
    trace: dict[str, object] | None = None,
) -> dict[str, object]:
    """Capture before compaction after the existing exact Cursor refresh."""
    trace = {} if trace is None else trace
    if provider == "cursor":
        return hook_cursor.pre_compact(payload, provider, env, trace=trace)
    hook_learn.capture_event(payload, provider, "pre-compact", env, trace)
    return {}


# Tests patch entries in this dict, so it must stay the one shared object.
HOOKS: dict[str, HookRunner] = {
    "session-start": _session_start,
    "prompt": hook.prompt_submit,
    "session-end": _session_end,
    "pre-compact": _pre_compact,
}


def _provider(args: Sequence[str]) -> str | None:
    """Return the value of ``--provider V`` or ``--provider=V``, if valid."""
    for n, arg in enumerate(args):
        if arg.startswith("--provider="):
            value = arg.partition("=")[2]
        elif arg == "--provider" and n + 1 < len(args):
            value = args[n + 1]
        else:
            continue
        return value if value in PROVIDERS else None
    return None


def _hook_actor(
    provider: str, payload: Mapping[str, Any], env: Mapping[str, str]
) -> str:
    """Name the caller for the call log, from the hook payload's session.

    The payload wins over an inherited session variable, which can belong to
    an outer session. The allowlist drops every Cursor actor.

    Returns:
        The actor field of the log line.
    """
    session = payload.get("session_id")
    if not isinstance(session, str):
        session = ""
    if session or provider == "cursor":
        return f"{provider}:{session_tag(session) or 'unknown'}"
    return obs.actor(env)


def _read_payload() -> dict[str, Any]:
    """Read the provider's JSON payload from stdin; ``{}`` if unreadable."""
    try:
        return hook.read_input(sys.stdin.buffer)
    except Exception:  # e.g. no stdin at all
        return {}


def _run_hook(
    run: HookRunner,
    payload: dict[str, Any],
    provider: str,
    env: Mapping[str, str],
    trace: dict[str, Any],
) -> dict[str, Any]:
    """Run one hook function, turning any failure into ``{}``."""
    try:
        return run(payload, provider, env, trace=trace)
    except Exception:  # the hook functions are fail-open already
        return {}


def _log_stage(
    event: str,
    provider: str,
    payload: Mapping[str, Any],
    env: Mapping[str, str],
    trace: Mapping[str, Any],
    body: str,
    started: float,
) -> None:
    """Append the hook's stage line to the call log, best effort."""
    stage = {k: v for k, v in trace.items() if k != "skipped"}
    with contextlib.suppress(Exception):  # logging must never fail a hook
        _log_lines(
            stage
            | {
                "cmd": f"hook {event}",
                "actor": _hook_actor(provider, payload, env),
                "exit": 0,
                "bytes_out": len(body),
                "ms": round((time.monotonic() - started) * 1000, 1),
            },
            env,
        )


def _log_lines(record: dict[str, Any], env: Mapping[str, str]) -> None:
    """Log a hook record, with every id of a start block.

    ``log_call`` halves an id list that is too long for its line, so the ids
    of a start block continue on more lines.
    """
    home = store.data_home(env)
    ids: list[str] = record.get("knowledge_ids", [])
    while (
        record["cmd"] == "hook session-start"
        and len(ids) > 1
        and not fits_line(record)
    ):
        count = len(ids) - 1
        while count > 1 and not fits_line(
            record | {"knowledge_ids": ids[:count]}
        ):
            count -= 1
        obs.log_call(home, record | {"knowledge_ids": ids[:count]}, env)
        ids = ids[count:]
        record = {key: record[key] for key in ("cmd", "actor")}
        record["knowledge_ids"] = ids
    obs.log_call(home, record, env)


def hook_main(argv: Sequence[str], env: Mapping[str, str]) -> int:
    """Run ``muninn hook EVENT --provider P``.

    The provider's payload arrives on stdin; its hook JSON (or ``{}``) goes
    to stdout.

    Args:
        argv: Arguments after the word ``hook``.
        env: Process environment.

    Returns:
        Always 0, whatever happens.
    """
    started = time.monotonic()
    payload = _read_payload()
    run = HOOKS.get(argv[0]) if argv else None
    provider = _provider(argv[1:])
    trace: dict[str, Any] = {}
    out: dict[str, Any] = {}
    if run and provider:
        out = _run_hook(run, payload, provider, env, trace)
    body = json.dumps(out, separators=(",", ":"))
    with contextlib.suppress(OSError):  # a closed pipe must not fail us
        print(body)
        sys.stdout.flush()
    if run and provider and trace.get("skipped") != "disabled":
        _log_stage(argv[0], provider, payload, env, trace, body, started)
    return 0
