"""Checks of ADR 0035 and its row in the ADR index."""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADR_DIR = ROOT / "docs" / "adr"
ADR_NAME = "0035-optional-local-monitoring.md"
STATUS = "Accepted 2026-12-06. It changes ADR 0001, ADR 0002 and ADR 0004."


def status_line(text: str) -> str:
    """Return the first non-blank line after the status heading.

    Args:
        text: The full text of an ADR file.

    Returns:
        The stripped line, or an empty string when no line follows the
        heading.
    """
    lines = text.splitlines()
    if "## Status" not in lines:
        return ""
    for line in lines[lines.index("## Status") + 1 :]:
        if line.strip():
            return line.strip()
    return ""


class Adr0035Test(unittest.TestCase):
    """The ADR file, its status, the brew question and the index row."""

    def setUp(self) -> None:
        self.adr = ADR_DIR / ADR_NAME

    def test_adr_file_exists(self) -> None:
        self.assertTrue(self.adr.is_file())

    def test_status_names_the_changed_adrs(self) -> None:
        text = self.adr.read_text(encoding="utf-8")
        self.assertEqual(status_line(text), STATUS)

    def test_brew_question_defaults_to_no(self) -> None:
        text = self.adr.read_text(encoding="utf-8")
        self.assertIn("[y/N]", text)
        lines = [line.strip() for line in text.splitlines()]
        self.assertIn("The default is no.", lines)

    def test_index_has_a_row_for_0035(self) -> None:
        index = (ADR_DIR / "README.md").read_text(encoding="utf-8")
        link = f"[0035]({ADR_NAME})"
        rows = [
            line
            for line in index.splitlines()
            if line.startswith(f"| {link} |")
        ]
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].rstrip(" |").endswith(STATUS))


if __name__ == "__main__":
    unittest.main()
