"""Content tombstones are plain SHA-256 tags. Muninn has no secret key.

Synthetic provider trees and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import unittest
from unittest import mock

from muninn import obs
from tests.cli_support import fake_run
from tests.erase_support import EraseCase
from tests.test_classify import PARENT, codex_meta, reply, user_msg
from tests.test_ingest import rollout

FORK = "thr-plain-fork"
JOURNAL = "tombstones.jsonl"
KEY = "tombstone.key"


def parent_records() -> list[dict[str, object]]:
    """A parent whose first and third turns are the same short text."""
    return [
        codex_meta("user", PARENT),
        user_msg(1, "yes"),
        reply(2, "a"),
        user_msg(3, "yes"),
    ]


def fork_records() -> list[dict[str, object]]:
    """A fork that replays the parent, then says yes again of its own."""
    return [
        codex_meta("user", FORK, forked_from_id=PARENT),
        user_msg(1, "yes"),
        reply(2, "a"),
        user_msg(3, "yes"),
        user_msg(4, "fork own"),
        user_msg(5, "yes"),
    ]


def plain_tag(role: str, text: str) -> str:
    """Return the plain content tag of one role and text.

    Args:
        role: The event role.
        text: The event text.

    Returns:
        ``ev2:`` and the hex SHA-256 of role, newline and text.
    """
    data = f"{role}\n{text}".encode()
    return "ev2:" + hashlib.sha256(data).hexdigest()


class PlainTagTests(EraseCase):
    """Erase writes plain tags, and no command needs a key."""

    def texts(self, thread: str) -> list[str]:
        """Return the stored event texts of a thread in order."""
        return [e[3] for e in self.events(thread)]

    def tags(self) -> list[str]:
        """Return the content tags of the tombstone journal."""
        path = self.home / JOURNAL
        rows = [json.loads(raw) for raw in path.read_text().splitlines()]
        return [row["line_sha256"] for row in rows if row.get("line") == 0]

    def erase_first_yes(self) -> dict[str, object]:
        """Ingest the parent and erase its first prompt.

        Returns:
            The erase answer.
        """
        self.write(rollout(PARENT), parent_records())
        self.run_ingest()
        return self.erase(event_ref=f"codex:{PARENT}:2.1")

    def test_content_tag_is_a_plain_hash_of_role_and_text(self) -> None:
        self.erase_first_yes()
        self.assertIn(plain_tag("user", "yes"), self.tags())
        self.assertFalse((self.home / KEY).exists())

    def test_fork_copy_is_still_dropped(self) -> None:
        self.erase_first_yes()
        self.write(rollout(FORK), fork_records())
        self.run_ingest()
        self.assertEqual(self.texts(FORK), ["fork own", "yes"])
        self.assertFalse((self.home / KEY).exists())

    def test_a_damaged_key_file_stops_nothing(self) -> None:
        path = self.home / KEY
        path.write_bytes(b"bad")
        path.chmod(0o600)
        out = self.erase_first_yes()
        self.assertEqual(out["residue"], 0)
        self.assertEqual(self.texts(PARENT), ["a", "yes"])
        self.write(rollout(FORK), fork_records())
        self.run_ingest()
        self.assertEqual(self.texts(FORK), ["fork own", "yes"])
        self.assertEqual(path.read_bytes(), b"bad")

    def test_no_key_module_and_no_doctor_check(self) -> None:
        self.assertIsNone(importlib.util.find_spec("muninn.tombstone_key"))
        self.erase_first_yes()
        with mock.patch.object(obs, "run", fake_run()):
            report = obs.doctor(self.home, self.env)
        names = [check["check"] for check in report["checks"]]
        self.assertTrue(names)
        self.assertNotIn("tombstone_key", names)


if __name__ == "__main__":
    unittest.main()
