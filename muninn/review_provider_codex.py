"""Build and decode one Codex CLI run, off unless the settings select it."""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import cast

from muninn import review_guard, review_prompt
from muninn.review_call import find_program
from muninn.review_json import canonical_json_value, load_object
from muninn.review_settings import Settings

NAME = "codex"
# Command runs are how the model reads. These reach past the read commands.
_REFUSED_ITEMS = {"mcp_tool_call", "web_search", "file_change"}
# Codex reports each command inside the shell that ran it. A shell from
# another path can be any program, so only these count as a shell.
_SHELLS = frozenset(
    folder + name
    for folder in ("", "/bin/", "/usr/bin/")
    for name in ("sh", "bash", "zsh")
) | {"/opt/homebrew/bin/zsh"}


def find_executable() -> str | None:
    """Find codex on PATH, then in the usual user install places."""
    return find_program(NAME)


def argv(
    settings: Settings, schema_json: str, executable: str, workdir: Path
) -> tuple[str, ...]:
    """Fix every option. The caller writes the schema file.

    Args:
        settings: Learner settings.
        schema_json: Answer schema, which the caller writes to
            ``schema.json`` beside the run folder.
        executable: Path of the codex program.
        workdir: Empty run folder.

    Returns:
        The full command line.
    """
    return (
        executable,
        "exec",
        "--ephemeral",
        "--ignore-user-config",
        "--ignore-rules",
        "--sandbox",
        "read-only",
        "--skip-git-repo-check",
        "-C",
        str(workdir),
        "--output-schema",
        str(workdir.parent / "schema.json"),
        "--json",
        "--model",
        settings.model,
        "-c",
        "model_reasoning_effort=" + settings.effort,
        "-c",
        'web_search="disabled"',
        "-c",
        "sandbox_workspace_write.network_access=false",
        "-",
    )


def _events(stdout: bytes) -> list[dict[str, object]]:
    """Return the item of each event line that has one."""
    items: list[dict[str, object]] = []
    # Only a newline ends an event. Command output may hold others.
    for line in stdout.decode("utf-8").split("\n"):
        if line.strip():
            item = load_object(line).get("item")
            if isinstance(item, dict):
                items.append(cast(dict[str, object], item))
    return items


def _reads(command: object) -> bool:
    """Tell whether a reported command is one Muninn read command."""
    if not isinstance(command, str):
        return False
    try:
        words = shlex.split(command)
        shelled = len(words) == 3 and words[0] in _SHELLS
        if shelled and words[1] in ("-lc", "-c"):
            command = words[2]
        call = {"tool_name": "Bash", "tool_input": {"command": command}}
        return review_guard.allowed(
            json.dumps(call), str(review_prompt.LAUNCHER)
        )
    except ValueError:
        return False


def _refused(item: dict[str, object]) -> bool:
    """Tell whether one item drops the whole answer."""
    if item.get("type") == "command_execution":
        return not _reads(item.get("command"))
    return item.get("type") in _REFUSED_ITEMS


def _final(items: list[dict[str, object]]) -> bytes:
    """Return the canonical last agent message.

    Raises:
        ValueError: If there is none, or it is not one JSON object.
    """
    said = [
        item.get("text")
        for item in items
        if item.get("type") == "agent_message"
    ]
    if not said or not all(isinstance(text, str) for text in said):
        raise ValueError("invalid_native_output")
    return canonical_json_value(load_object(cast(str, said[-1]))).encode()


def decode(stdout: bytes, limit: int) -> bytes:
    """Return the canonical final message of a run.

    The output of command runs does not count against the limit.

    Raises:
        ValueError: With rejected_validation for a refused tool or command,
            else with output_limit or invalid_native_output.
    """
    try:
        items = _events(stdout)
        refused = any(map(_refused, items))
        body = b"" if refused else _final(items)
    except (ValueError, RecursionError, UnicodeError):
        raise ValueError("invalid_native_output") from None
    if refused:
        raise ValueError("rejected_validation")
    if len(body) > limit:
        raise ValueError("output_limit")
    return body
