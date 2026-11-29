"""Build and decode one Claude CLI run."""

from __future__ import annotations

from pathlib import Path
from typing import cast

from muninn.review_call import find_program
from muninn.review_json import canonical_json_value, load_object
from muninn.review_prompt import LAUNCHER
from muninn.review_settings import Settings

NAME = "claude"
_READS = ("session", "open", "search", "quote-check")


def find_executable() -> str | None:
    """Find claude on PATH, then in the usual user install places."""
    return find_program(NAME)


def argv(
    settings: Settings, schema_json: str, executable: str, workdir: Path
) -> tuple[str, ...]:
    """Fix every option and allow the Muninn read commands.

    Args:
        settings: Learner settings.
        schema_json: Answer schema.
        executable: Path of the claude program.
        workdir: Unused. The caller starts the program there.

    Returns:
        The full command line.
    """
    allowed = tuple(f"Bash({LAUNCHER} {command}:*)" for command in _READS)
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
        '{"mcpServers":{}}',
        "--setting-sources",
        "",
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
