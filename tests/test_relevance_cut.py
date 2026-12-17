"""The cut of ``SESSIONS_LIMIT`` uses the same filter as the start blocks."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from muninn import obs_start_ratings
from muninn.obs_log import START_CMD
from tools.relevance import cut_sessions

GOOD_ID = "K_" + "a" * 32


def call(actor: str, ids: list[str]) -> str:
    """Give one start call as a log line."""
    record = {
        "cmd": START_CMD,
        "actor": actor,
        "at": 1.0,
        "knowledge_ids": ids,
    }
    return json.dumps(record)


class CutTests(unittest.TestCase):
    """The cut counts only the sessions that ``start_blocks`` keeps."""

    def test_an_actor_with_only_bad_ids_is_not_cut(self) -> None:
        limit = obs_start_ratings.SESSIONS_LIMIT
        with tempfile.TemporaryDirectory() as tmp:
            logs = Path(tmp)
            lines = [
                call("claude:good1", [GOOD_ID]),
                call("claude:good2", [GOOD_ID]),
                call("claude:bad1", ["not-an-item"]),
            ]
            (logs / "calls.jsonl").write_text(
                "\n".join(lines) + "\n", encoding="utf-8"
            )
            self.assertEqual(cut_sessions(logs, 1), 1)
            self.assertEqual(cut_sessions(logs, 2), 0)
            self.assertEqual(obs_start_ratings.SESSIONS_LIMIT, limit)


if __name__ == "__main__":
    unittest.main()
