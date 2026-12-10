"""The prompt hook keeps its advisory text and its two modes."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from muninn import hook_retrieval

HINT = (
    "<muninn-retrieval>\n"
    "For recorded decisions, preferences and rules, run `muninn know search"
    ' "<words>"`; check a K_ ID with `muninn know show --proof K_ID` and'
    " open its cited originals.\n"
    "For what earlier sessions said, tried or built, run `muninn search"
    ' "<words>"`; refine or widen if needed. For what the owner said,'
    " use `--kind prompt`; for assistant reports, use `--kind reply`. Open a"
    " hit with `muninn open REF --context 3`; E_ IDs are not open refs.\n"
    "For the exact words of a file or command output that a session saw,"
    " read `tool_output_hits` in the `search` answer, or use `--kind"
    " tool_output`.\n"
    "Previews only help you navigate: support past claims with opened"
    " originals. If history doesn't matter, skip. If relevant evidence is"
    " missing, say unknown.\n"
    "</muninn-retrieval>"
)


class PromptHintTests(unittest.TestCase):
    """Recall stays advisory and its fixed text stays the same."""

    def test_advisory_answer_is_the_fixed_text(self) -> None:
        out = hook_retrieval.advisory_output(
            {"prompt": "Evict the zebra cache after each rebuild."}
        )
        self.assertEqual(
            out,
            {
                "hookSpecificOutput": {
                    "hookEventName": "UserPromptSubmit",
                    "additionalContext": HINT,
                }
            },
        )

    def test_only_off_changes_the_mode(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            home = Path(raw)
            for name in ("recall.on", "recall.auto", "recall.inject"):
                (home / name).touch()
            self.assertEqual(hook_retrieval.recall_mode(home), "advisory")
            (home / "recall.off").touch()
            self.assertEqual(hook_retrieval.recall_mode(home), "off")


if __name__ == "__main__":
    unittest.main()
