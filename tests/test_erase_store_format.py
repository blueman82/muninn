"""Erase with shared texts and the raw line archive.

Synthetic Codex rollouts and a temp MUNINN_HOME only. Canaries are
synthetic.
"""

from __future__ import annotations

import sqlite3
import unittest
import zlib
from typing import Any

from muninn import erase_residue, query, store
from tests.erase_support import EraseCase
from tests.ingest_support import TID, line, rollout
from tests.test_classify import codex_meta, reply, user_msg

SHARED = "please run the shared check again"
CANARY = "CANARY-ARCHIVE-" + "w5" * 10
OTHER = "0199dddd-0000-4000-8000-000000000004"


class ArchiveEraseTests(EraseCase):
    """Erase removes a text or a raw line only with its last user."""

    def bodies(self) -> list[bytes]:
        """Return every archived raw line, decompressed.

        Returns:
            The line bytes, one item per ``raw_line`` row.
        """
        return [
            zlib.decompress(row[0])
            for row in self.conn.execute("SELECT body FROM raw_line")
        ]

    def ro(self) -> sqlite3.Connection:
        """Open a reader that closes at test cleanup.

        Returns:
            A read-only store connection.
        """
        conn = store.connect_ro(store.db_path(self.home))
        self.addCleanup(conn.close)
        return conn

    def hits(self, text: str) -> list[int]:
        """Search every project for a text.

        Args:
            text: The search text.

        Returns:
            The ids of the hits.
        """
        got = query.search(self.ro(), text, cwd="/", env={}, all_projects=True)
        return [hit["id"] for hit in got.get("hits", [])]

    def opened(self, ref: str) -> dict[str, Any]:
        """Open one event.

        Args:
            ref: The event REF.

        Returns:
            The open answer.
        """
        return query.open_event(self.ro(), ref, roots=self.roots)

    def test_shared_text_stays_until_its_last_event_is_erased(self) -> None:
        self.write(
            rollout(),
            [
                codex_meta("user", TID),
                user_msg(1, SHARED),
                reply(2, f"{CANARY} only here"),
            ],
        )
        self.write(
            rollout(OTHER),
            [codex_meta("user", OTHER), user_msg(1, SHARED)],
        )
        self.run_ingest()
        shared = line(user_msg(1, SHARED)).rstrip(b"\r\n")
        self.assertEqual(self.bodies().count(shared), 1)
        texts = "SELECT count(*) FROM event_text WHERE text = ?"
        out = self.erase(session=TID)
        self.assertEqual(self.bodies().count(shared), 1)
        self.assertEqual((out["residue"], out["vocab"]), (0, 0))
        self.assertEqual(self.count(texts, SHARED), 1)
        self.assertEqual(self.opened(f"codex:{OTHER}:2.1")["text"], SHARED)
        self.assertTrue(self.hits("shared check"))
        self.assertFalse(any(TID.encode() in b for b in self.bodies()))
        self.assertFalse(any(CANARY.encode() in b for b in self.bodies()))
        self.assertTrue(any(OTHER.encode() in b for b in self.bodies()))
        out = self.erase(session=OTHER)
        self.assertEqual((out["residue"], out["vocab"]), (0, 0))
        self.assertEqual(self.count(texts, SHARED), 0)
        self.assertEqual(self.hits("shared check"), [])
        self.assertEqual(self.bodies(), [])

    def test_archive_residue_reads_compressed_lines(self) -> None:
        body = zlib.compress(b'{"left":"' + CANARY.encode() + b'"}')
        self.conn.execute(
            "INSERT INTO raw_line(key, body) VALUES ('test-key', ?)", (body,)
        )
        needle = CANARY.encode()
        self.assertEqual(erase_residue.archive_residue(self.conn, [needle]), 1)
        absent = [b"no such needle here"]
        self.assertEqual(erase_residue.archive_residue(self.conn, absent), 0)

    def test_match_erases_text_found_only_in_the_raw_line(self) -> None:
        prompt = user_msg(1, "plain prompt here")
        prompt["toolUseResult"] = {"stdout": f"{CANARY} from a tool"}
        records = [codex_meta("user", TID), prompt, reply(2, "kept reply")]
        self.write(rollout(), records)
        self.run_ingest()
        self.assertTrue(any(CANARY.encode() in b for b in self.bodies()))
        out = self.erase(match=CANARY)
        self.assertEqual(out["residue"], 0)
        self.assertFalse(any(CANARY.encode() in b for b in self.bodies()))
        self.run_ingest()
        self.assertFalse(any(CANARY.encode() in b for b in self.bodies()))
        texts = [event[3] for event in self.events()]
        self.assertIn("kept reply", texts)
        self.assertNotIn("plain prompt here", texts)


if __name__ == "__main__":
    unittest.main()
