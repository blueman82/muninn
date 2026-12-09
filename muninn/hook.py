"""Provider hooks for SessionStart and UserPromptSubmit.

Stored context is framed as untrusted data and bounded.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import BinaryIO, Protocol, cast

from muninn import classify, knowledge_push, knowledge_read, scope, store
from muninn.hook_context import as_payload, env_for_provider, project_cwd
from muninn.hook_frame import BLOCK_LIMIT, USAGE, escape_delimiter, frame
from muninn.hook_notes import index_notes
from muninn.hook_retrieval import (
    MODE_OFF,
    RECALL_OFF,
    advisory_output,
    recall_mode,
)
from muninn.hook_start import render_block
from muninn.hook_status import (
    alert_line,
    learning_status,
    start_trace,
    status_line,
    store_reason,
)
from muninn.hook_status import failure_notice as _notice
from muninn.hook_status import scope_label as _label
from muninn.knowledge_imported import imported_entries
from muninn.obs_alerts import alert_codes
from muninn.platform_io import open_regular
from muninn.query.answers import knowledge_scopes
from muninn.review_settings import is_enabled

__all__ = [
    "BLOCK_LIMIT",
    "RECALL_OFF",
    "escape_delimiter",
    "prompt_submit",
    "read_input",
    "render_block",
    "session_start",
]

# Cursor shows no human line from a hook (ADR 0035).
ALERT_PROVIDERS = ("claude", "codex")


def _alerts(env: Mapping[str, str], provider: str) -> str:
    """Give the alert line for the provider, or an empty text.

    Args:
        env: Environment, for the data directory.
        provider: Provider that invoked the hook.

    Returns:
        The line of the active alert codes, or ``""`` when none is active.
    """
    if provider not in ALERT_PROVIDERS:
        return ""
    codes = alert_codes(store.data_home(env))
    return alert_line(codes) if codes else ""


# Codex counts additionalContext in tokens. SessionStart gets 1500
# (integrations/codex/hooks/hooks.json). Dense refs and timestamps cost
# about 1.8 characters a token. So the Codex block has a lower limit.
CODEX_BLOCK_LIMIT = 2800
MAX_INPUT = 64 * 1024  # bytes of hook payload read
FIRST_LINE = 1024 * 1024  # bytes of a transcript's first line read


class _Classifier(Protocol):
    """The ``muninn.classify`` calls the hook makes, with typed arguments."""

    def codex_thread(self, meta: dict[str, object]) -> classify.ThreadInfo:
        """Classify a Codex thread from its first record."""
        ...

    def claude_thread(
        self, rel_path: str, first: dict[str, object]
    ) -> classify.ThreadInfo:
        """Classify a Claude transcript from its path and first record."""
        ...


# The classifier's legacy dictionaries are typed at this call boundary.
_CLASSIFY = cast("_Classifier", classify)

# Builds the block text from an open read-only connection.
Builder = Callable[
    [
        sqlite3.Connection,
        Path,
        Mapping[str, object],
        Mapping[str, str],
        dict[str, object],
    ],
    str,
]


def read_input(stream: BinaryIO) -> dict[str, object]:
    """Read the hook payload from a binary stream.

    A bad payload must never fail a hook, so every problem gives ``{}``.

    Args:
        stream: Binary stream, usually stdin's buffer.

    Returns:
        The JSON object, read from at most ``MAX_INPUT`` bytes, else ``{}``.
    """
    try:
        raw = stream.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            return {}
        payload = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return {}
    # json.loads gives Any; JSON object keys are always strings.
    return (
        cast("dict[str, object]", payload) if isinstance(payload, dict) else {}
    )


def _read_first_line(path: str) -> bytes | None:
    """Read line 1 of a regular file, or None if it cannot be read safely."""
    try:
        with open_regular(Path(path)) as handle:
            return handle.readline(FIRST_LINE)
    except (OSError, ValueError):
        return None


def _first_record(path: str) -> dict[str, object] | None:
    """Parse line 1 of a transcript as a JSON object.

    Only a regular file is read, never through a symlink, never blocking on
    a FIFO, and at most ``FIRST_LINE`` bytes.

    Returns:
        The record, or None if the file is unsafe, unreadable or not a
        JSON object.
    """
    line = _read_first_line(path)
    if line is None:
        return None
    try:
        record = json.loads(line)  # a line cut at the cap is not JSON
    except (ValueError, RecursionError):
        return None
    # json.loads gives Any; JSON object keys are always strings.
    return (
        cast("dict[str, object]", record) if isinstance(record, dict) else None
    )


def _subagent(payload: Mapping[str, object], provider: str) -> bool:
    """Whether the transcript is a subagent or reviewer thread.

    Unknown, unreadable or unclassifiable counts as a main session, so a
    classification problem never silences a real session.

    Returns:
        True for a subagent or reviewer thread.
    """
    path = payload.get("transcript_path")
    if not isinstance(path, str) or not path:
        return False
    first = _first_record(path)
    if first is None:
        return False
    try:
        if provider == "codex":
            info = _CLASSIFY.codex_thread(first)
        else:
            info = _CLASSIFY.claude_thread(Path(path).as_posix(), first)
    except ValueError:
        return False
    return info.thread_class in ("subagent", "reviewer")


def _skip_as_subagent(payload: Mapping[str, object], provider: str) -> bool:
    """Like ``_subagent``, but any failure means "not a subagent"."""
    try:
        return _subagent(payload, provider)
    except Exception:  # an odd transcript is not a reason to stay silent
        return False


def _open(home: Path) -> sqlite3.Connection:
    """Open the store read-only.

    A crashed writer's hot journal is healed once if this process may
    write; otherwise ``HotJournalError`` propagates.

    Returns:
        A read-only connection.

    Raises:
        HotJournalError: If the journal is hot and cannot be healed.
    """
    db = store.db_path(home)
    try:
        return store.connect_ro(db)
    except store.HotJournalError:
        if not store.heal_hot_journal(db, home):
            raise
        return store.connect_ro(db)


def _build_text(
    build: Builder,
    payload: Mapping[str, object],
    env: Mapping[str, str],
    trace: dict[str, object],
) -> str:
    """Run the builder on a read-only connection.

    Any failure becomes a framed notice: a hook must tell the model that
    memory is unavailable rather than fail or say nothing.

    Returns:
        The block text, or a framed notice describing the failure.
    """
    opened = False
    try:
        home = store.data_home(env)
        conn = _open(home)
        opened = True
        try:
            return build(conn, home, payload, env, trace)
        finally:
            conn.close()
    except store.HotJournalError:
        trace["error"] = "hot_journal"
        return _notice("hot_journal")
    except store.StoreUnavailableError as exc:
        trace["error"] = "store_unavailable"
        trace["detail"] = store_reason(str(exc))
        return _notice("store_unavailable")
    except sqlite3.DatabaseError:
        trace["error"] = "store_unavailable"
        return _notice("store_unavailable")
    except ValueError as exc:
        code = (
            "review_policy_required"
            if str(exc) == "review_policy_required"
            else "context_unavailable" if opened else "store_unavailable"
        )
        trace["error"] = code
        return _notice(code)
    except Exception:  # fail open: never break the provider's session
        code = "context_unavailable" if opened else "store_unavailable"
        trace["error"] = code
        return _notice(code)


def _respond(
    payload: object,
    provider: str,
    env: Mapping[str, str],
    trace: dict[str, object] | None,
    build: Builder,
) -> dict[str, object]:
    """Answer SessionStart.

    Disabled or subagent gives ``{}``; otherwise ``build`` runs and its
    text is wrapped in the provider's hook output. An active alert line
    comes first in ``systemMessage``, also when the block has no text.

    Returns:
        The hook output, or ``{}`` when there is nothing to say.
    """
    trace = {} if trace is None else trace
    if env.get("MUNINN_HOOK_DISABLE") == "1":
        trace["skipped"] = "disabled"
        return {}
    data = as_payload(payload)
    if _skip_as_subagent(data, provider):
        trace["skipped"] = "subagent"
        return {}
    alerts = _alerts(env, provider)
    text = _build_text(build, data, env, trace)
    if not text:
        return {"systemMessage": alerts} if alerts else {}
    out: dict[str, object] = {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": text,
        }
    }
    issue = trace.pop("learning_notice", None)
    status = issue if isinstance(issue, str) else status_line(trace)
    out["systemMessage"] = f"{alerts}\n{status}" if alerts else status
    return out


def _start_block(
    conn: sqlite3.Connection,
    home: Path,
    payload: Mapping[str, object],
    env: Mapping[str, str],
    trace: dict[str, object],
    limit: int,
    flag: str = "",
) -> str:
    """Build the SessionStart block for the payload's repository."""
    cwd = project_cwd(payload, env)
    with knowledge_read.read_snapshot(conn):
        if not is_enabled(home):
            trace["learning_notice"] = learning_status()
        ids = scope.scope_ids_for_read(conn, cwd)
        label = _label(conn, ids, cwd)
        project = next(iter(knowledge_scopes(conn, ids, False)), None)
        if project is None:
            trace["knowledge_ids"] = []
            block = frame(
                "",
                [
                    "This project has no indexed project memory yet.",
                    "A later indexing pass can add its project mapping. "
                    "A later startup, resume, clear, or compact can read it.",
                    USAGE,
                ],
            )
            return block if len(block.encode()) <= limit else ""
        # Every eligible memory. Page 1 shows as many as fit.
        context = knowledge_push.knowledge_context(
            conn, project, None, time.time()
        )
        text, shown = render_block(
            context,
            label,
            notes=index_notes(home),
            limit=limit,
            flag=flag,
            imported=imported_entries(conn, ids, time.time()),
        )
    start_trace(shown, context, trace)
    return text


def session_start(
    payload: object,
    provider: str,
    env: Mapping[str, str],
    *,
    trace: dict[str, object] | None = None,
) -> dict[str, object]:
    """Handle SessionStart: push the mapped project's eligible context.

    The provider's fixed byte cap bounds complete notes, the compact guide
    index and rendered UTF-8 output.

    Args:
        payload: The provider's hook payload; non-objects count as empty.
        provider: ``claude`` or ``codex``.
        env: Environment, for the data directory and kill switch.
        trace: If given, receives counts and the skip or error code for the
            stage log.

    Returns:
        The provider's hook output, or ``{}``.
    """
    env = env_for_provider(env, provider)
    limit = CODEX_BLOCK_LIMIT if provider == "codex" else BLOCK_LIMIT
    flag = " --provider codex" if provider == "codex" else ""
    build = partial(_start_block, limit=limit, flag=flag)
    return _respond(payload, provider, env, trace, build)


def prompt_submit(
    payload: object,
    provider: str,
    env: Mapping[str, str],
    *,
    trace: dict[str, object] | None = None,
) -> dict[str, object]:
    """Handle UserPromptSubmit in off or advisory mode.

    Advisory sends static search guidance. No mode reads the store, so a
    prompt never gets memory text or earlier event text. Empty, slash and
    subagent prompts get no guidance. Each mode adds the alert line of
    ``alerts.json`` as ``systemMessage`` when an alert is active.

    Args:
        payload: The provider's hook payload; non-objects count as empty.
        provider: ``claude`` or ``codex``.
        env: Environment, for the data directory and kill switches.
        trace: If given, receives the skip code for the stage log.

    Returns:
        The provider's hook output, or ``{}``.
    """
    env = env_for_provider(env, provider)
    trace = {} if trace is None else trace
    if env.get("MUNINN_HOOK_DISABLE") == "1":
        trace["skipped"] = "disabled"
        return {}
    # Recall off must not hide an alert (ADR 0035).
    alerts = _alerts(env, provider)
    shown: dict[str, object] = {"systemMessage": alerts} if alerts else {}
    if recall_mode(store.data_home(env)) == MODE_OFF:  # owner switch
        trace["skipped"] = "recall_off"
        return shown
    trace["skipped"] = "recall_advisory"
    if _skip_as_subagent(as_payload(payload), provider):
        return shown
    return advisory_output(payload) | shown
