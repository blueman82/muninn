"""Build and decode one Claude CLI run."""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path
from typing import cast

from muninn import review_guard
from muninn.review_call import find_program
from muninn.review_json import canonical_json_value, load_object
from muninn.review_prompt import LAUNCHER
from muninn.review_settings import Settings

NAME = "claude"


def find_executable() -> str | None:
    """Find claude on PATH, then in the usual user install places."""
    return find_program(NAME)


def _hook_settings() -> str:
    """Give the settings text that puts the guard before each tool call."""
    words = (
        sys.executable,
        "-I",
        "-B",
        str(Path(review_guard.__file__).resolve()),
        str(LAUNCHER),
    )
    # A hook that fails to start must refuse too.
    command = shlex.join(words) + " || exit 2"
    hook = {"type": "command", "command": command}
    return canonical_json_value(
        {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [hook]}]}}
    )


def argv(
    settings: Settings, schema_json: str, executable: str, workdir: Path
) -> tuple[str, ...]:
    """Fix every option so the run can only use the Muninn read commands.

    Args:
        settings: Learner settings.
        schema_json: Answer schema.
        executable: Path of the claude program.
        workdir: Unused; the caller starts the program there.

    Returns:
        The full command line.
    """
    allowed = tuple(
        f"Bash({LAUNCHER} {command}:*)" for command in review_guard.READS
    )
    return (
        executable,
        "-p",
        "--json-schema",
        schema_json,
        "--output-format",
        "json",
        "--tools",
        "Bash",
        "--allowedTools",
        *allowed,
        "--strict-mcp-config",
        "--mcp-config",
        json.dumps({"mcpServers": {}}, separators=(",", ":")),
        "--setting-sources",
        "",
        "--settings",
        _hook_settings(),
        "--no-session-persistence",
        "--disable-slash-commands",
        "--model",
        settings.model,
        "--effort",
        settings.effort,
    )


def decode(stdout: bytes, limit: int) -> bytes:
    """Return the canonical structured result of a successful run.

    Raises:
        ValueError: With cli_failed for an error answer, else with
            output_limit or invalid_native_output.
    """
    try:
        envelope = load_object(stdout)
    except (ValueError, RecursionError, UnicodeError):
        raise ValueError("invalid_native_output") from None
    if envelope.get("is_error") is True:
        raise ValueError("cli_failed")
    result = envelope.get("structured_output")
    if (
        envelope.get("type") != "result"
        or envelope.get("subtype") != "success"
        or envelope.get("is_error") is not False
        or not isinstance(result, dict)
    ):
        raise ValueError("invalid_native_output")
    body = canonical_json_value(cast(dict[str, object], result)).encode()
    if len(body) > limit:
        raise ValueError("output_limit")
    return body
