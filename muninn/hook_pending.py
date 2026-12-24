"""Carry the end of a session from a hook to the poller in a small file.

The hook takes no lock for this and waits for nothing. The poller captures the
session after its next good pass, so the last lines are indexed by then.
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
import time
import uuid
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import cast

from muninn import hook_cursor, hook_learn, platform_io, review_settings, store
from muninn.hook_context import as_payload
from muninn.hook_learn import HookCapture
from muninn.knowledge_models import Provider
from muninn.obs_log import log_poller
from muninn.review_db import database
from muninn.review_settings import POLICY

# The folder in the data directory. It has mode 0700, its files 0600.
FOLDER = "review-pending"
# Only files with these names are ours. The second is a write that a kill
# stopped before its rename.
_NOTE = re.compile(r"[0-9a-f]{32}\.json")
_HALF = re.compile(r"\.[0-9a-f]{32}\.json\..+")
_MAX_FILES = 1000
_MAX_BYTES = 8192
# A capture that cannot read its data ends as a loss after this time. The
# time in which no poller ran does not count.
_KEEP_S = 86_400.0
# After a try that met a reader, leave the store to its readers this long.
_READER_TURN_S = 5.0
_ENV = ("CURSOR_PROJECT_DIR", "MUNINN_CURSOR_DB")
# The native fields that a capture checks. None of them holds chat text.
_FIELDS = (
    "agent_id",
    "context_tokens",
    "context_usage_percent",
    "context_window_size",
    "conversation_id",
    "cursor_version",
    "cwd",
    "duration_ms",
    "generation_id",
    "hook_event_name",
    "is_background_agent",
    "is_first_compaction",
    "message_count",
    "messages_to_compact",
    "model",
    "reason",
    "session_id",
    "transcript_path",
    "trigger",
    "turn_id",
    "workspace_roots",
)


class _DamagedError(ValueError):
    """The content of a note is wrong, so no later try can use it."""


def _folder(home: Path) -> Path:
    """Name the folder of the notes.

    Returns:
        The folder, which can be absent.

    Raises:
        OSError: If it is a link. Its files are not ours.
    """
    folder = home / FOLDER
    if folder.is_symlink():
        raise OSError("the folder of the notes is a link")
    return folder


def _usable(note: Mapping[str, object]) -> bool:
    """Tell if the poller can use this note.

    Returns:
        False if a field has a wrong type or value.

    Raises:
        UnicodeError: If a text has a character that no path can hold.
    """
    json.dumps(note, ensure_ascii=False).encode()
    provider, event = note.get("provider"), note.get("event")
    return (
        isinstance(provider, str)
        and isinstance(event, str)
        and isinstance(note.get("env"), Mapping)
        and hook_learn.valid_event(
            provider, event, as_payload(note.get("payload"))
        )
    )


def _write(home: Path, note: dict[str, object]) -> Path:
    """Write a new note.

    Returns:
        The file.

    Raises:
        OSError: If the file cannot be written.
        ValueError: If there is no room for it.
    """
    folder = _folder(home)
    platform_io.ensure_private_dir(folder)
    if (
        # A Cursor note gets this field after its import.
        len(json.dumps(note | {"imported": True})) > _MAX_BYTES
        or sum(1 for _ in folder.iterdir()) >= _MAX_FILES
    ):
        raise ValueError("no room")
    path = folder / f"{uuid.uuid4().hex}.json"
    store.write_json_atomic(path, note)
    return path


def _keep(
    home: Path,
    provider: str,
    event: str,
    data: Mapping[str, object],
    env: Mapping[str, str],
) -> tuple[Path | None, dict[str, object], str | None]:
    """Write the note of one event while learning is on.

    Returns:
        The file or None, the note, and the code of a loss or None.
    """
    note: dict[str, object] = {
        "provider": provider,
        "event": event,
        # The poller can have other values, or none.
        "env": {key: env.get(key, "") for key in _ENV},
        "payload": {key: data[key] for key in _FIELDS if key in data}
        # These can hold free text. The capture only needs a valid value.
        | {"custom_instructions": None, "final_status": "noted"},
    }
    try:
        # Learning off is the user's choice, so the hook records nothing.
        if not review_settings.load(home).enabled:
            return None, note, None
        if hook_learn.valid_event(provider, event, data) and _usable(note):
            return _write(home, note), note, None
    except (UnicodeError, RecursionError):
        pass
    except (OSError, ValueError):
        return None, note, "unavailable"
    return None, note, "rejected_validation"


def capture(
    payload: object,
    provider: str,
    event: str,
    env: Mapping[str, str],
    trace: dict[str, object],
) -> dict[str, object]:
    """Note a session boundary for the poller, and refresh a Cursor chat.

    Args:
        payload: The provider's hook payload.
        provider: The hook provider.
        event: ``session-end`` or ``pre-compact``.
        env: Environment, for the data directory and kill switch.
        trace: Receives counts and a skip or error code.

    Returns:
        The output for the provider.
    """
    if env.get("MUNINN_HOOK_DISABLE") == "1":
        trace["skipped"] = "disabled"
        return {}
    home, data = store.data_home(env), as_payload(payload)
    # The note is first: a provider can stop the hook at any time.
    path, note, code = _keep(home, provider, event, data, env)
    if code:
        trace["error"] = code
        hook_learn.record_capture(home, HookCapture(False, (), code), env)
    if provider != "cursor":
        return {}
    if event == "session-end":
        out = hook_cursor.session_end(payload, provider, env, trace=trace)
    else:
        out = hook_cursor.pre_compact(payload, provider, env, trace=trace)
    if path and "error" not in trace and "counts" in trace:
        with contextlib.suppress(OSError):  # then the poller imports again
            store.write_json_atomic(path, note | {"imported": True})
    if path and "user_message" in out and "error" in trace:
        out["user_message"] = f"{out['user_message']} Muninn will try again."
    return out


def _read(path: Path) -> Mapping[str, object]:
    """Read one note without following a link or waiting for a pipe.

    Returns:
        The note.

    Raises:
        OSError: If the file cannot be read now, or is not a regular file.
        _DamagedError: If the content is wrong.
    """
    with platform_io.open_regular(path) as handle:
        raw = handle.read(_MAX_BYTES + 1)
    try:
        note = as_payload(json.loads(raw))
        good = len(raw) <= _MAX_BYTES and _usable(note)
    except (ValueError, RecursionError) as exc:
        raise _DamagedError from exc
    if not good:
        raise _DamagedError
    return note


def _import(
    home: Path, note: Mapping[str, object], env: Mapping[str, str]
) -> str | None:
    """Repeat the Cursor import that the hook could not do.

    Returns:
        None after the import, else the code of the capture.
    """
    # The import waits 5 s for a reader and keeps new readers out for that
    # time. So test for readers first, with the short wait.
    try:
        with database(home, transaction=False) as conn:
            conn.execute("BEGIN EXCLUSIVE")
            conn.execute("ROLLBACK")
    except (
        store.BusyError,
        store.StoreUnavailableError,
        sqlite3.Error,
    ) as exc:
        return hook_learn.failed_capture(exc).code
    trace: dict[str, object] = {}
    hook_cursor.refresh(
        note.get("payload"),
        "cursor",
        env,
        str(note.get("event")),
        trace,
    )
    if "skipped" in trace:
        return "rejected_scope"
    if "error" not in trace:
        return None
    # An ended chat can be empty. A chat that compacts has messages, so its
    # absence from the database of Cursor is only temporary.
    empty = trace["error"] == "cursor_import_empty"
    ended = note.get("event") == "session-end"
    return "source_unavailable" if empty and ended else "unavailable"


def _end(home: Path, path: Path, code: str, env: Mapping[str, str]) -> None:
    """Remove a note that gave no capture, and log the loss."""
    path.unlink(missing_ok=True)
    hook_learn.record_capture(home, HookCapture(False, (), code), env)


def _take(
    home: Path, path: Path, env: Mapping[str, str], since: float
) -> bool:
    """Do the capture of one note and log its end.

    Returns:
        False when the store is busy, so the note stays.
    """
    try:
        note = _read(path)
    except _DamagedError:
        _end(home, path, "rejected_validation", env)
        return True
    stored = as_payload(note.get("env"))
    env = {**env, **{key: str(stored.get(key, "")) for key in _ENV}}
    code = None
    if note.get("provider") == "cursor" and not note.get("imported"):
        code = _import(home, note, env)
    result = (
        HookCapture(False, (), code)
        if code
        else hook_learn.capture_boundary(
            home,
            cast(Provider, note.get("provider")),
            str(note.get("event")),
            json.dumps(note.get("payload")).encode(),
            POLICY,
            env,
        )
    )
    if result.code == "review_enqueue_busy":
        return False
    if result.code == "unavailable" and time.time() - since < _KEEP_S:
        return True
    path.unlink(missing_ok=True)
    hook_learn.record_capture(home, result, env)
    return True


class Notes:
    """Do the noted captures between the passes of the poller."""

    def __init__(
        self, home: Path, env: Mapping[str, str], alive: Callable[[], None]
    ) -> None:
        """Wait for the first good pass.

        Args:
            home: Data directory.
            env: Environment of the poller.
            alive: Called before each capture. It can raise to stop.
        """
        self.home = home
        self.env = env
        self.alive = alive
        # Unix time when the last good pass began, or 0 when all is done.
        self.began = 0.0
        self._resume_at = 0.0
        self._started = time.time()
        # The names of the notes with an error that is in the log.
        self._logged: set[str] = set()

    def tick(self) -> None:
        """Do the notes from before the last good pass, if any wait."""
        if not self.began or time.monotonic() < self._resume_at:
            return
        self._resume_at = time.monotonic() + _READER_TURN_S
        try:
            done = self._replay()
        except Exception as exc:  # learning must go on without the notes
            self._log(FOLDER, exc)
            done = True
        if done:
            self.began = self._resume_at = 0.0

    def _log(self, name: str, exc: Exception) -> None:
        """Log the class of an error, one time for each note."""
        if name not in self._logged:
            self._logged.add(name)
            log_poller(
                self.home, {"event": "error", "exc": type(exc).__name__}
            )

    def _replay(self) -> bool:
        """Do each note. False when the store is busy."""
        folder = _folder(self.home)
        paths = list(folder.iterdir()) if folder.is_dir() else []
        if not paths:
            return True
        enabled = review_settings.load(self.home).enabled
        for path in paths:
            self.alive()
            try:
                if not self._do(path, enabled):
                    return False
            except FileNotFoundError:  # an erase can remove it
                continue
            except Exception as exc:  # the next note can be good
                self._log(path.name, exc)
        return True

    def _do(self, path: Path, enabled: bool) -> bool:
        """Do one file of the folder. False when the store is busy."""
        now, written = time.time(), path.lstat().st_mtime
        if _HALF.fullmatch(path.name):
            if not enabled or now - written > 60:
                path.unlink()
        elif not _NOTE.fullmatch(path.name):
            pass
        elif not enabled:
            path.unlink()
        # A pass that ran at the time can miss the last lines. A time in the
        # future is wrong and must not hold the note.
        elif not self.began <= written <= now:
            late = written if written <= now else 0.0
            since = max(late, self._started)
            try:
                return _take(self.home, path, self.env, since)
            except Exception:
                if now - since < _KEEP_S:
                    raise
                _end(self.home, path, "unavailable", self.env)
        return True


def forget(home: Path, sessions: Collection[tuple[str, str]]) -> None:
    """Remove the notes of erased sessions.

    Args:
        home: Data directory.
        sessions: Provider and session id of each session.
    """
    # The erase is complete, so nothing here can change its answer. The
    # capture of a note that stays finds no session, and then the poller
    # removes the note.
    with contextlib.suppress(Exception):
        for path in _folder(home).iterdir():
            with contextlib.suppress(Exception):
                if not _NOTE.fullmatch(path.name):
                    continue
                note = _read(path)
                data = as_payload(note.get("payload"))
                provider = note.get("provider")
                cursor = provider == "cursor"
                key = "conversation_id" if cursor else "session_id"
                if (provider, data.get(key)) in sessions:
                    path.unlink()
