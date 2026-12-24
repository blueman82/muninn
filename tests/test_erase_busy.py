"""An erase or a scrub that meets a long read answers ``busy``.

Synthetic Codex rollouts and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from unittest import mock

from muninn import erase, erase_busy, erase_origin, scrub, store
from muninn.hook_pending import FOLDER
from muninn.platform_io import ensure_private_dir
from muninn.tombstone_names import TOMBSTONE_FILE
from muninn.tombstones import TombstoneRow, append_tombstones
from tests.cli_support import CliCase

ONE = "11111111-1111-4111-8111-111111111111"
TWO = "22222222-2222-4222-8222-222222222222"
WORD = "quokkaword"
FAST = tuple(
    "PRAGMA busy_timeout=50" if "busy_timeout" in pragma else pragma
    for pragma in store.WRITER_PRAGMAS
)


class LongReadTests(CliCase):
    """Hold one read open and run the commands that remove text."""

    def setUp(self) -> None:
        super().setUp()
        self.session(ONE, f"{WORD} one", "hi")
        self.session(TWO, "other words", "hi")
        self.assertEqual(self.muninn("ingest")[0], 0)
        self.enterContext(mock.patch.object(store, "_WRITER_PRAGMAS", FAST))
        self.journal = self.home / TOMBSTONE_FILE
        self.reader = self.enterContext(
            closing(sqlite3.connect(store.db_path(self.home)))
        )

    def read(self) -> None:
        """Start a read that stays open."""
        self.reader.execute("BEGIN")
        self.reader.execute("SELECT count(*) FROM event").fetchone()

    def stored(self) -> int:
        """Count the events that hold the word."""
        with closing(store.connect_ro(store.db_path(self.home))) as conn:
            return conn.execute(
                "SELECT count(*) FROM event WHERE text LIKE ?", (f"%{WORD}%",)
            ).fetchone()[0]

    def refused(self, *argv: str) -> None:
        """Run a command and require a busy answer with no change."""
        code, out, err = self.muninn(*argv)
        self.assertEqual((code, err), (3, ""), out)
        self.assertEqual(out["error"], "busy")
        self.assertEqual(out["note"], erase_busy.BUSY["note"])
        self.reader.rollback()
        self.assertEqual(self.stored(), 1)

    def read_after_the_record(self) -> Callable[..., None]:
        """Return an append that starts the read directly after it."""

        def append(home: Path, rows: list[TombstoneRow]) -> None:
            append_tombstones(home, rows)
            self.assertIn(ONE, self.journal.read_text())
            self.read()

        return append

    def refused_after_the_record(self) -> None:
        """Start the read between the tombstones and the commit."""
        with mock.patch.object(
            erase, "append_tombstones", self.read_after_the_record()
        ):
            self.refused("erase", "--yes", "--session", ONE)

    def test_a_read_before_the_erase_records_nothing(self) -> None:
        self.read()
        self.refused("erase", "--yes", "--session", ONE)
        self.assertFalse(self.journal.exists())

    def test_a_read_after_the_record_takes_it_back(self) -> None:
        self.refused_after_the_record()
        self.assertFalse(self.journal.exists())
        code, out, _ = self.muninn("erase", "--yes", "--session", ONE)
        self.assertEqual((code, out["residue"]), (0, 0), out)
        self.assertEqual(self.stored(), 0)

    def test_a_refused_erase_keeps_the_note_of_the_session(self) -> None:
        note = self.home / FOLDER / f"{1:032x}.json"
        ensure_private_dir(note.parent)
        store.write_json_atomic(
            note,
            {
                "provider": "codex",
                "event": "session-end",
                "env": {},
                "payload": {
                    "hook_event_name": "SessionEnd",
                    "session_id": ONE,
                    "cwd": "/repo",
                    "transcript_path": "/repo/one.jsonl",
                    "reason": "other",
                },
            },
        )
        self.refused_after_the_record()
        self.assertTrue(note.exists())
        self.assertEqual(self.muninn("erase", "--yes", "--session", ONE)[0], 0)
        self.assertFalse(note.exists())

    def test_the_tombstones_of_an_earlier_erase_stay(self) -> None:
        self.assertEqual(self.muninn("erase", "--yes", "--session", TWO)[0], 0)
        before = self.journal.read_bytes()
        self.refused_after_the_record()
        self.assertEqual(self.journal.read_bytes(), before)

    def test_a_record_that_cannot_go_is_reported(self) -> None:
        with (
            mock.patch.object(
                erase, "append_tombstones", self.read_after_the_record()
            ),
            mock.patch.object(erase_busy, "sync_path", side_effect=OSError),
        ):
            code, out, _ = self.muninn("erase", "--yes", "--session", ONE)
        self.assertEqual((code, out["error"]), (4, "store_unavailable"))
        self.assertIn("the erase can be recorded", out["detail"])

    def test_a_read_stops_a_scrub_before_and_in_the_change(self) -> None:
        self.read()
        self.refused("scrub", WORD, "--yes")
        change = scrub.scrub_rows.search_index

        def index(
            conn: sqlite3.Connection, forms: list[str], apply: bool
        ) -> None:
            change(conn, forms, apply)
            self.read()

        with mock.patch.object(scrub.scrub_rows, "search_index", index):
            self.refused("scrub", WORD, "--yes")
        self.assertEqual(self.muninn("scrub", WORD, "--yes")[0], 0)
        self.assertEqual(self.stored(), 0)

    def test_a_read_stops_an_origin_erase(self) -> None:
        with closing(store.connect_rw(store.db_path(self.home))) as conn:
            conn.execute("INSERT INTO origin(id, label) VALUES ('o1', 'far')")
        self.read()
        self.refused("erase", "--origin", "far", "--yes")
        delete = erase_origin._delete

        def stopped(conn: sqlite3.Connection, origin: str) -> None:
            delete(conn, origin)
            self.read()

        with mock.patch.object(erase_origin, "_delete", stopped):
            self.refused("erase", "--origin", "far", "--yes")
        self.assertEqual(
            self.muninn("erase", "--origin", "far", "--yes")[0], 0
        )

    def test_a_read_stops_compact(self) -> None:
        self.read()
        code, out, _ = self.muninn("compact")
        self.assertEqual((code, out["error"]), (3, "busy"))

    def test_another_store_error_is_not_busy(self) -> None:
        with (
            mock.patch.object(
                erase, "_commit", side_effect=sqlite3.OperationalError("x")
            ),
            self.assertRaises(sqlite3.OperationalError),
        ):
            self.muninn("erase", "--yes", "--session", ONE)
        self.assertIn(ONE, self.journal.read_text())
