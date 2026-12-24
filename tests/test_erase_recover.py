"""The poller completes a recorded erase that a crash left half done."""

from __future__ import annotations

from unittest import mock

from muninn import cli_serve, store, store_maint
from tests.home_support import interrupt_erasure
from tests.ingest_support import TID
from tests.notes_support import NotesCase


class EraseRecoverTests(NotesCase):
    """A poller that runs, and a crash of an erase in another process."""

    def setUp(self) -> None:
        super().setUp()
        self.serve = self.poller()

    def found(self) -> int:
        """Count the events that a search can find."""
        return self.conn.execute("SELECT count(*) FROM event").fetchone()[0]

    def test_the_next_pass_completes_the_erase(self) -> None:
        self.step(self.serve)
        interrupt_erasure(self.home, TID)
        self.assertGreater(self.found(), 0)
        self.step(self.serve)
        self.assertEqual(self.found(), 0)
        self.step(self.serve)
        self.assertEqual(self.found(), 0)

    def test_a_writer_at_the_start_does_not_postpone_it_for_long(self) -> None:
        interrupt_erasure(self.home, TID)
        with (
            store.writer_lock(self.home, wait_s=0),
            mock.patch.object(cli_serve, "WRITER_WAIT_S", 0),
            mock.patch.object(cli_serve.signal, "signal"),
        ):
            self.serve.prepare()
        self.assertGreater(self.found(), 0)
        self.step(self.serve)
        self.assertEqual(self.found(), 0)

    def test_a_reader_does_not_stop_the_start(self) -> None:
        interrupt_erasure(self.home, TID)
        with (
            self.reader(),
            mock.patch.object(store_maint, "COMMIT_WAIT_MS", 20),
            mock.patch.object(cli_serve.signal, "signal"),
        ):
            self.serve.prepare()
            self.step(self.serve)
        self.assertGreater(self.found(), 0)
        self.step(self.serve)
        self.assertEqual(self.found(), 0)

    def test_a_pass_with_an_error_also_completes_it(self) -> None:
        interrupt_erasure(self.home, TID)
        with mock.patch.object(self.serve, "_ingest", side_effect=OSError):
            self.step(self.serve)
        self.assertEqual(self.found(), 0)

    def test_a_usual_pass_takes_no_lock_for_this(self) -> None:
        interrupt_erasure(self.home, TID)
        self.step(self.serve)
        with mock.patch.object(store_maint, "maintenance_connection") as used:
            self.step(self.serve)
            self.step(self.serve)
        used.assert_not_called()
