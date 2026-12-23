"""Shared setup of the erase tests with a short session id.

Synthetic Codex rollouts and a temp MUNINN_HOME only.
"""

from __future__ import annotations

from typing import Any

from muninn.tombstone_names import TOMBSTONE_FILE
from tests.cli_support import CliCase
from tests.home_support import initialize
from tests.store_move_support import rows

ONE = "abcdef12-1111-4222-8333-444455556666"
TWO = "abcdef12-9999-4222-8333-444455556666"
THREE = "abcdef12-aaaa-4222-8333-444455556666"
FOUR = "abcdef12-bbbb-4222-8333-444455556666"
OTHER = "0199bbbb-0000-4000-8000-000000000003"
SHORT = "abcdef12"
NOWHERE = "ffff0000"
NEVER = "0199ffff-0000-4000-8000-0000000000aa"
LABEL = "Ana Example"


class ShortIdCase(CliCase):
    """A local store with the sessions ONE and OTHER."""

    def setUp(self) -> None:
        super().setUp()
        self.conn.close()
        initialize(self.home)
        self.session(ONE, "first prompt of one", "first reply of one")
        self.session(OTHER, "first prompt of other", "reply of other")
        self.ingest()

    def ingest(self) -> None:
        """Run ``muninn ingest`` and require exit 0."""
        code, out, _ = self.muninn("ingest")
        self.assertEqual(code, 0, out)

    def add_two(self) -> None:
        """Add the session TWO, whose id starts like the id of ONE."""
        self.session(TWO, "first prompt of two", "first reply of two")
        self.ingest()

    def add_four(self) -> None:
        """Add TWO, THREE and FOUR, so four ids start like ONE."""
        self.session(TWO, "first prompt of two", "first reply of two")
        self.session(THREE, "first prompt of three", "reply of three")
        self.session(FOUR, "first prompt of four", "reply of four")
        self.ingest()

    def four_counts(self) -> dict[str, int]:
        """Return the event count of each of the five sessions.

        Returns:
            Session id to event count.
        """
        ids = (ONE, TWO, THREE, FOUR, OTHER)
        return {root: self.events_of(root) for root in ids}

    def events_of(self, root: str) -> int:
        """Count the stored events of one local session.

        Args:
            root: The full session id.

        Returns:
            The number of events.
        """
        sql = (
            "SELECT count(*) FROM event e JOIN source s"
            " ON s.id = e.source_id"
            f" WHERE s.session_root = '{root}' AND s.origin = 'local'"
        )
        return int(rows(self.home, sql)[0][0])

    def tombstones(self) -> int:
        """Count the tombstone rows of the store.

        Returns:
            The number of rows.
        """
        sql = "SELECT count(*) FROM tombstone"
        return int(rows(self.home, sql)[0][0])

    def erase(self, *argv: str) -> tuple[int, Any]:
        """Run ``muninn erase`` with more flags.

        Args:
            *argv: The flags after ``erase``.

        Returns:
            The exit code and the JSON answer.
        """
        code, out, _ = self.muninn("erase", *argv)
        return code, out

    def assert_nothing_gone(self, before: dict[str, int]) -> None:
        """Require the same events, no tombstone row and no journal.

        Args:
            before: The event count of each session before the call.
        """
        after = {root: self.events_of(root) for root in before}
        self.assertEqual(after, before)
        self.assertEqual(self.tombstones(), 0)
        self.assertFalse((self.home / TOMBSTONE_FILE).exists())

    def counts(self) -> dict[str, int]:
        """Return the event count of each session of the store.

        Returns:
            Session id to event count, for ONE, TWO and OTHER.
        """
        return {root: self.events_of(root) for root in (ONE, TWO, OTHER)}
