"""An erase and the summary lines that Codex writes after it.

Synthetic rollouts and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import json
import unittest

from muninn import scrub, store_text
from tests.classify_support import reply, user_msg
from tests.erase_support import EraseCase
from tests.ingest_support import rollout
from tests.test_erase_copies import A, head
from tests.test_erase_inplace import LONG, MARK, REF, many

FORK = A[:-1] + ("0" if A[-1] != "0" else "1")
KEY = "synthetic-key-123"


class OpenCodexChatTests(EraseCase):
    """Codex repeats the messages in a summary line after an erase."""

    def test_a_summary_after_the_erase_has_no_erased_text(self) -> None:
        """A kept message and a word in a different field stay."""
        path = self.write(
            rollout(A),
            [head(), user_msg(1, LONG), reply(2, "kept words"), reply(3, "x")],
        )
        self.run_ingest()
        self.erase(event_ref=REF)
        self.erase(event_ref=f"codex:{A}:4.1")
        line = {**many(LONG, "kept words", "x"), "mode": "x"}
        line = {**line, "note": {"text": "x "}}
        rest = {"mode": "x", "note": {"text": MARK}}
        self.append(path, [line, user_msg(5, LONG), line])
        for full in (False, True):
            self.run_ingest(full=full)
            source = self.need_source(A)["id"]
            bodies = [
                json.loads(store_text.archived(self.conn, source, n) or b"")
                for n in (5, 7)
            ]
            self.assertEqual(
                bodies,
                [
                    {**many(MARK, "kept words", MARK), **rest},
                    {**many(LONG, "kept words", MARK), **rest},
                ],
            )
            self.bump(path)

    def scrubbed_summary(self, *later: str) -> object:
        """Scrub a word of a changed line, erase more and read again."""
        chat = [head(), user_msg(1, LONG), reply(2, "kept words")]
        path = self.write(rollout(A), chat)
        self.run_ingest()
        self.erase(event_ref=REF)
        self.append(path, [many(LONG, "kept words", f"a {KEY} z")])
        self.run_ingest()
        scrub.scrub(
            self.conn, home=self.home, text=KEY, yes=True, env=self.env
        )
        for ref in later:
            self.erase(event_ref=ref)
        self.bump(path)
        self.run_ingest(full=True)
        source = self.need_source(A)["id"]
        return json.loads(store_text.archived(self.conn, source, 4) or b"")

    def test_a_scrub_of_a_changed_line_stays(self) -> None:
        """The full read finds the scrub record of the line."""
        self.assertEqual(
            self.scrubbed_summary(), many(MARK, "kept words", f"a {MARK} z")
        )

    def test_a_scrub_and_one_more_erase_stay(self) -> None:
        """The second erase changes the line one more time."""
        self.assertEqual(
            self.scrubbed_summary(f"codex:{A}:3.1"),
            many(MARK, MARK, f"a {MARK} z"),
        )

    def test_a_summary_in_a_fork_has_no_erased_text(self) -> None:
        """The fork uses the tombstones of its parent."""
        self.write(rollout(A), [head(), user_msg(1, LONG)])
        fork = self.write(
            rollout(FORK), [head(FORK, A), reply(2, "fork words")]
        )
        self.run_ingest()
        self.erase(event_ref=REF)
        self.append(fork, [many(LONG, "fork words")])
        self.run_ingest()
        body = store_text.archived(self.conn, self.need_source(FORK)["id"], 3)
        self.assertEqual(json.loads(body or b""), many(MARK, "fork words"))


if __name__ == "__main__":
    unittest.main()
