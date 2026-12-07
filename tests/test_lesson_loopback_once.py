"""The loopback address of the exporter is written in one place only."""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "muninn"
ADDRESS = "127.0.0.1"


def places() -> list[str]:
    """Find each string literal in the package that equals the address.

    Returns:
        One ``path:line`` text for each such literal.
    """
    found: list[str] = []
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found.extend(
            f"{path.name}:{node.lineno}"
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and node.value == ADDRESS
        )
    return found


class LoopbackOnceTests(unittest.TestCase):
    """The parser and the server use the one shared constant."""

    def test_the_address_is_written_once(self) -> None:
        self.assertEqual(len(places()), 1, places())


if __name__ == "__main__":
    unittest.main()
