"""Check that a refused or skipped line does not drop owner messages."""

from __future__ import annotations

from tests.ingest_support import line
from tests.test_classify import reply, user_msg
from tests.test_review_read_limit_admission import LimitCase, head


class BrokenLineTests(LimitCase):
    """Catch-up passes over a line that did not parse."""

    def chat(self, broken: bytes) -> None:
        """Index a chat of three turns with raw bytes before the second.

        Args:
            broken: Raw bytes of extra lines.
        """
        first = [head(), user_msg(1, "q one"), reply(2, "a one")]
        later = [user_msg(3, "q two"), reply(4, "a two")]
        later += [user_msg(5, "q three"), reply(6, "a three")]
        self.records = first + later
        self.path.write_bytes(
            b"".join(map(line, first)) + broken + b"".join(map(line, later))
        )
        self.bump(self.path)
        self.run_ingest(full=True)

    def test_message_after_a_broken_line_is_learned(self) -> None:
        """Catch-up skips only the broken line and writes one log record."""
        self.chat(b"{broken\n")
        self.settle()
        self.assertEqual(self.covered(), sorted(self.candidates()))
        self.assertEqual(
            [r.get("error_code") for r in self.skipped()],
            ["rejected_evidence"],
        )
        self.assertEqual(self.skipped()[0].get("skipped_lines"), 1)

    def test_refused_part_does_not_drop_later_parts(self) -> None:
        """A parse issue on a message line skips only the part of it."""
        self.chat(b"")
        self.conn.execute(
            "INSERT INTO source_issue SELECT id,4,1.0,'invalid_json' "
            "FROM source"
        )
        self.settle()
        wanted = sorted(self.candidates() - {4})
        self.assertEqual(self.covered(), wanted)
        self.assertEqual(len(self.skipped()), 1)


class UnindexedRecordTests(LimitCase):
    """A large record with no event is the only line that Muninn skips."""

    def test_messages_around_a_large_unindexed_record_are_learned(
        self,
    ) -> None:
        """The message before it stays, and the skip has one log record."""
        noise = {"type": "event_msg", "payload": {"text": "z" * 70_000}}
        before = [head(), user_msg(1, "q one")]
        after = [user_msg(3, "q two"), reply(4, "a two")]
        self.load([*before, noise, *after])
        self.settle()
        self.assertEqual(self.candidates(), {2, 4, 5})
        self.assertEqual(self.covered(), [2, 4, 5])
        self.assertEqual(self.windows(), [(1, 2), (4, 5)])
        self.assertEqual([r.get("skipped_lines") for r in self.skipped()], [1])

    def test_new_lines_that_start_with_a_large_record_stay_together(
        self,
    ) -> None:
        """Muninn skips the record once and makes one part of the rest."""
        self.load([head(), user_msg(1, "q one"), reply(2, "a one")])
        self.settle()
        # A part that ran does not join the lines that follow it.
        self.conn.execute("UPDATE review_request SET state='completed'")
        noise = {"type": "event_msg", "payload": {"text": "z" * 70_000}}
        later = [user_msg(4, "q two"), reply(5, "a two")]
        later += [user_msg(6, "q three"), reply(7, "a three")]
        self.records += [noise, *later]
        self.append(self.path, self.records[3:])
        self.run_ingest()
        self.settle()
        self.assertEqual(self.windows(), [(1, 3), (5, 8)])
        self.assertEqual([r.get("skipped_lines") for r in self.skipped()], [1])
