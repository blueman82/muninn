"""Reject malformed tombstone intent and keep valid legacy metadata.

Synthetic provider trees and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import json
from typing import Any

from muninn import erase, tombstones
from tests.erase_support import EraseCase
from tests.test_erase_hardening import PARENT


class LogParseTests(EraseCase):
    """Reject malformed intent and retain valid legacy metadata."""

    def rows(self, *extra: dict[str, Any]) -> int:
        """Write the log with one good row plus ``extra``; reapply it."""
        good: dict[str, Any] = {
            "provider": "codex",
            "level": "line",
            "thread_id": PARENT,
            "line": 2,
            "line_sha256": "a" * 64,
            "created_at": 1.0,
        }
        text = "\n".join(json.dumps(r) for r in (good, *extra)) + "\n"
        path = self.home / tombstones.TOMBSTONE_FILE
        path.write_text(text)
        path.chmod(0o600)
        return erase.reapply_tombstones(self.conn, self.home)

    def test_bool_and_odd_fields_are_rejected(self) -> None:
        base: dict[str, Any] = {
            "provider": "codex",
            "level": "line",
            "thread_id": PARENT,
            "line_sha256": "b" * 64,
        }
        bad = [
            base | {"line": True},
            base | {"line": 3, "created_at": "yesterday"},
            base | {"line": 3, "created_at": True},
            base | {"line": 3, "level": "file"},
        ]
        for row in bad:
            with self.subTest(row=row):
                with self.assertRaisesRegex(
                    ValueError, "^erasure_intent_invalid$"
                ):
                    self.rows(row)
                self.assertEqual(
                    self.conn.execute(
                        "SELECT count(*) FROM tombstone"
                    ).fetchone()[0],
                    0,
                )
                self.assertFalse(self.conn.in_transaction)

    def test_an_int_line_and_a_number_stamp_are_kept(self) -> None:
        more = {
            "provider": "claude",
            "level": "line",
            "thread_id": "t",
            "line": 7,
            "line_sha256": "c" * 64,
            "created_at": 2,
        }
        self.assertEqual(self.rows(more), 2)
