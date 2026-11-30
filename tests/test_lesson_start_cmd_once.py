"""The log name of the SessionStart hook is written in one place only."""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "muninn"
NAME = "hook session-start"


def places() -> list[str]:
    """Find each string literal in the package that equals the name.

    Returns:
        One ``path:line`` text for each such literal.
    """
    found: list[str] = []
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found.extend(
            f"{path.name}:{node.lineno}"
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and node.value == NAME
        )
    return found


class StartCmdOnceTests(unittest.TestCase):
    """A reader of the call log uses the one shared constant."""

    def test_the_name_is_written_once(self) -> None:
        self.assertEqual(len(places()), 1, places())


if __name__ == "__main__":
    unittest.main()
