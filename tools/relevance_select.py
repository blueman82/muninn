"""Which sessions a relevance run uses: the freeze record and the owner."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, cast

# Codex transcripts have no entrypoint, so their ``source`` tells the same.
CODEX_OWNER_SOURCE = "cli"
CLAUDE_OWNER_ENTRYPOINTS = ("cli", "desktop", "claude-desktop")
# The runs of a code factory work in a folder under this one.
FACTORY_FOLDER = ".codeumbrella"
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True)
class Freeze:
    """The record that fixes the holdout of sessions by date."""

    commit: str
    date: str
    salt: str


def read_freeze(path: Path) -> Freeze:
    """Read a freeze record.

    Args:
        path: A JSON file with the texts ``commit``, ``date`` and ``salt``.

    Returns:
        The record.

    Raises:
        OSError: If the system cannot read the file.
        ValueError: If the file is not such a record.
    """
    data: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("freeze_record_not_an_object")
    entry = cast("dict[str, object]", data)
    commit, day, salt = (entry.get(k) for k in ("commit", "date", "salt"))
    if not (
        isinstance(commit, str)
        and isinstance(day, str)
        and isinstance(salt, str)
        and _DATE.fullmatch(day)
    ):
        raise ValueError("freeze_record_bad_field")
    date.fromisoformat(day)
    return Freeze(commit, day, salt)


def owner_transcript(provider: str, path: Path) -> bool:
    """Tell if a person started the session of a transcript.

    Args:
        provider: The provider name.
        path: The transcript of the primary thread.

    Returns:
        True for an interactive start outside a factory folder. False
        also when the function cannot read the transcript.
    """
    try:
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                try:
                    record: object = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(record, dict):
                    continue
                entry = cast("dict[str, Any]", record)
                if provider == "claude" and "entrypoint" in entry:
                    started = entry["entrypoint"] in CLAUDE_OWNER_ENTRYPOINTS
                elif entry.get("type") == "session_meta":
                    entry = cast("dict[str, Any]", entry.get("payload") or {})
                    started = entry.get("source") == CODEX_OWNER_SOURCE
                else:
                    continue
                folder = Path(str(entry.get("cwd") or ""))
                return started and FACTORY_FOLDER not in folder.parts
    except OSError:
        return False
    return False
