"""Refuse each tool call of a learning run that is not a Muninn read.

Claude Code runs this file as the ``PreToolUse`` hook of a learning run, so
it imports the standard library only. Exit code 2 refuses a call. A hook
that only crashes does not refuse, so each failure here ends with code 2.
"""

from __future__ import annotations

import json
import re
import shlex
import sys
from typing import Any

READS = ("session", "open", "search", "quote-check")
# Each can start a second command or reach a file. Quotes do not excuse one.
_OPERATORS = frozenset(";|&$`<>()\n\r")
# Text that the shell does not expand: an escape or a quoted span.
_LITERAL = re.compile(r"""\\.|'[^']*'|"(?:\\.|[^"\\])*\"""")
# Outside quotes, the shell can turn these into names of files.
_EXPANSION = re.compile(r"[*?\[{~^#]|(?:^|\s)=")


def allowed(call: str, launcher: str) -> bool:
    """Tell whether one hook input is a permitted tool call.

    Args:
        call: The JSON text that Claude Code gives to the hook.
        launcher: Full path of the ``bin/muninn`` of the running code.

    Returns:
        True for the answer tool and for one read command of the launcher.

    Raises:
        KeyError: If the input lacks a field.
        TypeError: If the input is not the expected shape.
        ValueError: If the hook cannot read the input or the command.
    """
    value: Any = json.loads(call)
    if value["tool_name"] == "StructuredOutput":
        return True
    if value["tool_name"] != "Bash":
        return False
    command: Any = value["tool_input"]["command"]
    if (
        not isinstance(command, str)
        or _OPERATORS.intersection(command)
        or len(command.splitlines()) != 1
        or _EXPANSION.search(_LITERAL.sub("Q", command))
    ):
        return False
    words = shlex.split(command)
    return len(words) > 1 and words[0] == launcher and words[1] in READS


def main(argv: list[str]) -> int:
    """Judge the call on standard input. Refuse when in doubt.

    Args:
        argv: The program name and the launcher path.

    Returns:
        0 to let the call pass, else 2.
    """
    try:
        if allowed(sys.stdin.read(), argv[1]):
            return 0
    except Exception:
        pass
    print(
        "Only the muninn read commands run here, with no shell operator, "
        "no line break and no unquoted wildcard.",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
