"""An erase also removes the raw lines that repeat an erased message.

Synthetic Codex rollouts and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import unittest
from contextlib import closing
from pathlib import Path

from muninn import store, store_text
from tests.classify_support import codex_meta, reply, user_msg
from tests.cli_support import CliCase
from tests.erase_support import EraseCase
from tests.ingest_support import Record, rollout

A = "0199aaaa-0000-4000-8000-000000000001"
FORK = "0199bbbb-0000-4000-8000-000000000002"
WORDS = 'the "erased" caf\u00e9 words'


def twin(text: str) -> Record:
    """Make the second line that Codex writes for a user message."""
    return {
        "timestamp": "2026-01-01T00:00:01Z",
        "type": "event_msg",
        "payload": {"type": "user_message", "message": text},
    }


def head(thread: str = A, parent: str | None = None) -> Record:
    """Make line 1 of a user thread, or of a fork of another thread."""
    record = codex_meta("user", thread)
    if parent:
        payload = record["payload"]
        assert isinstance(payload, dict)
        payload["forked_from_id"] = parent
    return record


class CopyLineTests(EraseCase):
    """The provider writes a message two times, and one is an event."""

    def lines(self, thread: str = A) -> list[int]:
        """Return the archived line numbers of a thread."""
        return [
            row[0]
            for row in self.conn.execute(
                "SELECT l.line FROM source_line l JOIN source s"
                " ON s.id = l.source_id WHERE s.thread_id = ?"
                " ORDER BY l.line",
                (thread,),
            )
        ]

    def bodies(self) -> bytes:
        """Return all archived raw lines."""
        return b"\n".join(b for _, b in store_text.raw_lines(self.conn))

    def load(self, *records: Record, thread: str = A) -> Path:
        """Write one rollout and ingest it."""
        path = self.write(rollout(thread), list(records))
        self.run_ingest()
        return path

    def test_an_event_erase_removes_the_copy_and_counts_it(self) -> None:
        """The dry run gives the same number as the erase."""
        self.load(head(), user_msg(1, WORDS), twin(WORDS), reply(3, "ok"))
        ref = f"codex:{A}:2.1"
        self.assertEqual(self.erase(event_ref=ref, dry_run=True)["lines"], 2)
        self.assertEqual(self.lines(), [1, 2, 3, 4])
        out = self.erase(event_ref=ref)
        self.assertEqual((out["lines"], out["residue"]), (2, 0))
        self.assertEqual(self.lines(), [1, 4])
        self.assertNotIn(b"words", self.bodies())

    def test_a_rescan_does_not_bring_the_copy_back(self) -> None:
        """New lines and a full read keep the two lines out."""
        path = self.load(head(), user_msg(1, WORDS), twin(WORDS))
        self.erase(event_ref=f"codex:{A}:2.1")
        self.append(path, [reply(4, "later")])
        self.run_ingest()
        self.assertEqual(self.lines(), [1, 4])
        self.bump(path)
        self.run_ingest(full=True)
        self.assertEqual(self.lines(), [1, 4])

    def test_a_backfill_does_not_bring_the_copy_back(self) -> None:
        """The archive of old lines can be complete or wait at the erase."""
        for waits in (False, True):
            with self.subTest(waits=waits):
                thread = FORK if waits else A
                path = self.load(
                    head(thread),
                    user_msg(1, WORDS),
                    twin(WORDS),
                    thread=thread,
                )
                ident = self.need_source(thread)["id"]
                if waits:
                    self.conn.execute(
                        "DELETE FROM source_line WHERE source_id = ?",
                        (ident,),
                    )
                self.erase(event_ref=f"codex:{thread}:2.1")
                self.conn.execute(
                    "INSERT INTO raw_backfill(source_id) VALUES (?)", (ident,)
                )
                self.append(path, [reply(4, "later")])
                self.run_ingest()
                self.assertEqual(
                    self.count("SELECT count(*) FROM raw_backfill"), 0
                )
                self.assertNotIn(2, self.lines(thread))
                self.assertNotIn(3, self.lines(thread))

    def test_a_fork_loses_its_copies_too(self) -> None:
        """The fork holds the message with an event and without one."""
        shared = [user_msg(1, WORDS), twin(WORDS)]
        self.load(head(), *shared)
        self.load(
            head(FORK, A), *shared, user_msg(4, "own words"), thread=FORK
        )
        for thread in (A, FORK):
            self.assertIn(3, self.lines(thread))
        out = self.erase(event_ref=f"codex:{A}:2.1")
        self.assertEqual((out["lines"], out["residue"]), (4, 0))
        self.assertEqual(self.lines(A), [1])
        self.assertEqual(self.lines(FORK), [1, 4])

    def test_a_fork_with_only_the_copy_loses_it(self) -> None:
        """No event of the fork leads to the line."""
        self.load(head(), user_msg(1, WORDS))
        self.load(head(FORK, A), twin(WORDS), user_msg(3, "own"), thread=FORK)
        self.erase(event_ref=f"codex:{A}:2.1")
        self.assertEqual(self.lines(FORK), [1, 3])

    def test_an_unrelated_thread_keeps_its_line(self) -> None:
        """The same words in another conversation are not a copy."""
        self.load(head(), user_msg(1, WORDS))
        self.load(head(FORK), twin(WORDS), user_msg(3, "own"), thread=FORK)
        self.erase(event_ref=f"codex:{A}:2.1")
        self.assertEqual(self.lines(FORK), [1, 2, 3])

    def test_linked_evidence_loses_its_copy(self) -> None:
        """The match is in a memory, and the message is its evidence."""
        self.load(head(), user_msg(1, WORDS), twin(WORDS), reply(3, "ok"))
        self.note("zanzibar guidance", A, 2)
        self.conn.commit()
        self.erase(match="zanzibar")
        self.assertEqual(self.lines(), [1, 4])

    def test_equal_messages_keep_the_copies_until_the_last_erase(
        self,
    ) -> None:
        """Nothing tells which event a copy belongs to."""
        self.load(
            head(),
            user_msg(1, "yes"),
            twin("yes"),
            user_msg(3, "yes"),
            twin("yes"),
        )
        self.erase(event_ref=f"codex:{A}:2.1")
        self.assertEqual(self.lines(), [1, 3, 4, 5])
        self.assertEqual(self.events(A), [(4, 1, "prompt", "yes")])
        self.erase(event_ref=f"codex:{A}:4.1")
        self.assertEqual(self.lines(), [1])

    def test_only_a_complete_message_text_is_a_copy(self) -> None:
        """A part of a text, a quotation and a name stay."""
        note = twin("yes, and more")
        named = twin("other")
        named["branch"] = "yes"
        self.load(
            head(), user_msg(1, "yes"), note, named, reply(4, "you said yes")
        )
        self.erase(event_ref=f"codex:{A}:2.1")
        self.assertEqual(self.lines(), [1, 3, 4, 5])

    def test_a_line_with_other_text_keeps_the_other_text(self) -> None:
        """It can be the only record of the other text."""
        history = [{"content": [{"text": WORDS}, {"text": "a summary"}]}]
        lines: list[Record] = [
            {"type": "compacted", "payload": {"replacement_history": history}},
            {**twin(WORDS), "note": "a different text"},
            {**twin(WORDS), "input": {"pattern": "only_here"}},
        ]
        self.load(head(), user_msg(1, WORDS), *lines, twin(WORDS))
        out = self.erase(event_ref=f"codex:{A}:2.1")
        self.assertEqual((out["lines"], self.lines()), (2, [1, 3, 4, 5]))
        self.assertEqual((out["scrubbed_lines"], out["residue"]), (3, 0))
        for text in (b"a summary", b"a different text", b"only_here"):
            self.assertIn(text, self.bodies())
        self.assertNotIn(b"erased", self.bodies())

    def test_a_last_prompt_line_stays(self) -> None:
        """Its removal would cancel memories of many parts of the chat."""
        for text in (WORDS, "yes"):
            self.load(head(), user_msg(1, text), {"lastPrompt": text})
            self.erase(event_ref=f"codex:{A}:2.1")
            self.assertEqual(self.lines(), [1, 3])

    def test_the_first_record_of_a_thread_stays(self) -> None:
        """A full read needs it, also when it repeats the text."""
        first = head()
        payload = first["payload"]
        assert isinstance(payload, dict)
        payload["base_instructions"] = {"text": WORDS}
        self.load(first, user_msg(1, WORDS), twin(WORDS))
        self.erase(event_ref=f"codex:{A}:2.1")
        self.assertEqual(self.lines(), [1])


class BundleCopyTests(CliCase):
    """An event erase in a bundle follows the same rule."""

    def test_a_bundle_erase_removes_the_copy(self) -> None:
        """The dry run gives the same counts as the erase."""
        self.write(
            rollout(A),
            [
                codex_meta("user", A, cwd=str(self.repo)),
                user_msg(1, WORDS),
                twin(WORDS),
                reply(3, "ok"),
            ],
        )
        self.muninn("ingest")
        bundle = self.tmp / "bundle"
        self.muninn("export", "--to", str(bundle))
        argv = ("erase", "--bundle", str(bundle), "--event", f"codex:{A}:2.1")
        dry = self.muninn(*argv, "--dry-run")[1]["removed"]
        out = self.muninn(*argv, "--yes")[1]
        self.assertEqual((dry["raw_lines"], out["removed"]), (2, dry))
        with closing(store.connect_ro(bundle / "muninn.sqlite")) as conn:
            bodies = b"".join(b for _, b in store_text.raw_lines(conn))
        self.assertNotIn(b"words", bodies)


if __name__ == "__main__":
    unittest.main()
