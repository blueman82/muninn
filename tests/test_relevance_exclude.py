"""The relevance measure: excluded lost sessions and ``unrated``."""

from __future__ import annotations

import json
import tempfile
import unittest
from functools import cache
from pathlib import Path
from typing import Any

from tests.relevance_support import LOST_ITEM, make_scenario
from tests.test_relevance_measure import UNRATED, parsed, run_measure

START_CMD = "hook session-start"
UNRATED_PARTS = UNRATED[1:5]
# A lost session with a full ID. The call log keeps its first 12 marks.
LOST_FULL = "5ce000ff-0000-4000-8000-000000000000"
LOST_TAG = LOST_FULL[:12]
# Two newest lost tags of the scenario, and a tag with no block.
LOST_TAGS = ("zz00000052", "zz00000051", "zz99999999")


@cache
def lost_runs() -> dict[str, Any]:
    """Run the measure on the scenario with exclude lists of lost sessions.

    The call log gets one more lost block, the newest of all. Its actor has
    the call-log tag of ``LOST_FULL``.

    Returns:
        The finished processes with no list, with tags and with a full ID.
    """
    with tempfile.TemporaryDirectory() as text:
        raw = Path(text)
        home, roots = make_scenario(raw)
        line = {
            "actor": f"claude:{LOST_TAG}",
            "at": 1795000000.0,
            "cmd": START_CMD,
            "knowledge_ids": [LOST_ITEM],
        }
        with (home / "calls.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(line) + "\n")
        tags = raw / "tags.txt"
        tags.write_text("\n".join(LOST_TAGS) + "\n")
        full = raw / "full.txt"
        full.write_text(f"{LOST_FULL}\n")
        args = ("--home", str(home), "--roots", roots)
        skip = "--exclude-sessions"
        return {
            "plain": run_measure(raw, *args),
            "tags": run_measure(raw, *args, skip, str(tags)),
            "full": run_measure(raw, *args, skip, str(full)),
        }


class ExcludedLostSessionTests(unittest.TestCase):
    """An excluded lost session adds no item to ``unrated``."""

    def unrated(self, name: str) -> dict[str, Any]:
        """Return the Claude ``unrated`` section of a run that ended well.

        Args:
            name: The name of the run.

        Returns:
            The section.
        """
        done = lost_runs()[name]
        self.assertEqual(done.returncode, 0, done.stderr)
        return parsed(done)["claude"]["unrated"]

    def test_plain_run_counts_each_lost_block(self) -> None:
        part = self.unrated("plain")
        self.assertEqual(part["items"], 50)
        self.assertEqual(part["unresolved"], 48)
        self.assertEqual(part["before_request"], 2)

    def test_excluded_tags_leave_unrated(self) -> None:
        part = self.unrated("tags")
        self.assertEqual(part["items"], 48)
        self.assertEqual(part["unresolved"], 46)
        self.assertEqual(part["before_request"], 2)

    def test_excluded_full_id_leaves_unrated(self) -> None:
        part = self.unrated("full")
        self.assertEqual(part["items"], 49)
        self.assertEqual(part["unresolved"], 47)
        self.assertEqual(part["before_request"], 2)

    def test_unrated_parts_still_add_up(self) -> None:
        for name in ("plain", "tags", "full"):
            part = self.unrated(name)
            total = sum(part[key] for key in UNRATED_PARTS)
            with self.subTest(run=name):
                self.assertEqual(total, part["items"])


if __name__ == "__main__":
    unittest.main()
