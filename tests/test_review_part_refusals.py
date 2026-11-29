"""Check that a refused part does not drop the owner messages after it."""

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
