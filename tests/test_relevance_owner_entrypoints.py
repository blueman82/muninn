"""The owner rule keeps only the entrypoints that the spec allows."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tools.relevance_select import owner_transcript


def first_line(entrypoint: str) -> str:
    """Give one Claude transcript line with an entrypoint."""
    record = {"entrypoint": entrypoint, "cwd": "/home/a/project"}
    return json.dumps(record) + "\n"


class OwnerEntrypointTests(unittest.TestCase):
    """Only ``cli`` and ``desktop`` mark a session that a person started."""

    def check(self, entrypoint: str) -> bool:
        """Run the owner rule on a transcript with one entrypoint."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.jsonl"
            path.write_text(first_line(entrypoint), encoding="utf-8")
            return owner_transcript("claude", path)

    def test_allowed_entrypoints_are_owner(self) -> None:
        self.assertTrue(self.check("cli"))
        self.assertTrue(self.check("desktop"))

    def test_other_entrypoints_are_not_owner(self) -> None:
        for entrypoint in ("claude-desktop", "sdk-cli", "sdk-py", ""):
            with self.subTest(entrypoint=entrypoint):
                self.assertFalse(self.check(entrypoint))


if __name__ == "__main__":
    unittest.main()
