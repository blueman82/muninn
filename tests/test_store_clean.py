"""The poller clears erased text from empty space without a user step."""

from __future__ import annotations

import json
import time
from argparse import Namespace
from contextlib import closing
from unittest import mock

from muninn import (
    cli_maint,
    cli_serve,
    erase,
    scrub,
    store,
    store_maint,
    tombstones,
)
from muninn.store_clean import PATIENCE_S, QUIET_S
from muninn.store_mark import CLEAN_FILE
from tests.home_support import interrupt_erasure
from tests.ingest_support import TID
from tests.notes_support import NotesCase

LEFT = "quokka sentence in empty space of the store file"


class StoreCleanTests(NotesCase):
    """Real erase commands and the real poller step."""

    def setUp(self) -> None:
        super().setUp()
        self.mark = self.home / CLEAN_FILE
        self.serve = self.poller()
        self.serve.cleaner.tick(QUIET_S)
        self.assertTrue(self.mark.exists())
        with closing(store.connect_rw(store.db_path(self.home))) as conn:
            conn.execute("PRAGMA secure_delete=OFF")
            conn.execute("CREATE TABLE junk(x)")
            conn.execute("INSERT INTO junk VALUES (?)", (f"{LEFT} " * 500,))
            conn.execute("DROP TABLE junk")
        self.assertTrue(self.holds())

    def holds(self) -> bool:
        """Tell if the store file has the leftover."""
        return LEFT.encode() in store.db_path(self.home).read_bytes()

    def quiet(self, poller: cli_serve._Poller | None = None) -> None:
        """Run one pass that comes after a long time with no news."""
        poller = poller or self.serve
        poller.quiet = round(QUIET_S / poller.interval)
        poller.cleaner.next_try = 0.0
        self.step(poller)

    def erase(self, session: str = TID) -> dict[str, object]:
        """Erase one session with the real function."""
        return erase.run_erase(self.home, session=session, env=self.env)

    def log_events(self) -> list[str]:
        """Read the event names of the poller log."""
        text = (self.home / "poller.log").read_text()
        return [json.loads(row)["event"] for row in text.splitlines()]

    def test_a_clean_store_gets_no_vacuum_and_no_lock(self) -> None:
        with mock.patch("muninn.store_clean.maintenance_connection") as used:
            self.quiet()
        used.assert_not_called()

    def test_a_store_of_an_earlier_version_gets_one(self) -> None:
        self.mark.unlink()
        self.quiet()
        self.assertFalse(self.holds())
        self.assertTrue(self.mark.exists())
        self.assertIn("clean", self.log_events())

    def test_it_waits_for_a_quiet_time_but_not_for_ever(self) -> None:
        self.mark.unlink()
        self.step(self.serve)
        self.assertTrue(self.holds())
        with mock.patch("muninn.store_clean.PATIENCE_S", 0.0):
            self.step(self.serve)
        self.assertFalse(self.holds())

    def test_a_stop_before_the_commit(self) -> None:
        interrupt_erasure(self.home, TID)
        self.quiet()
        self.assertFalse(self.holds())
        count = self.conn.execute("SELECT count(*) FROM event").fetchone()
        self.assertEqual(count[0], 0)

    def test_a_stop_after_the_commit(self) -> None:
        """The erase is complete, so its replay removes no row."""
        with (
            mock.patch.object(
                erase, "leftovers", side_effect=KeyboardInterrupt
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.erase()
        self.assertFalse(self.mark.exists())
        self.quiet()
        self.assertFalse(self.holds())

    def test_a_reader_or_a_full_disk_only_postpones_it(self) -> None:
        self.mark.unlink()
        with self.reader():
            self.quiet()
        self.assertTrue(self.holds())
        with mock.patch("shutil.disk_usage") as disk:
            disk.return_value.free = 1
            self.quiet()
        self.assertTrue(self.holds())
        status = json.loads((self.home / "status.json").read_text())
        self.assertIsNone(status.get("last_error"))
        self.assertEqual(self.log_events().count("clean_failed"), 2)
        self.quiet()
        self.assertFalse(self.holds())

    def test_a_stop_request_ends_it_and_keeps_the_store(self) -> None:
        self.mark.unlink()
        with (
            mock.patch("muninn.store_clean._STEPS", 1),
            mock.patch.object(self.serve.cleaner, "stop", lambda: True),
        ):
            self.quiet()
        self.assertFalse(self.mark.exists())
        check = self.conn.execute("PRAGMA quick_check").fetchone()
        self.assertEqual(check[0], "ok")
        self.quiet()
        self.assertFalse(self.holds())

    def test_many_free_pages_also_cause_it(self) -> None:
        with (
            mock.patch.object(store_maint, "FREE_WARN_BYTES", 0),
            mock.patch.object(store_maint, "FREE_WARN_RATIO", 0.0),
        ):
            self.quiet()
        self.assertFalse(self.holds())

    def test_a_check_that_finds_nothing_does_not_answer_for_all(self) -> None:
        """The check looks for a sample, and this text is not in it."""
        self.assertEqual(self.erase()["residue"], 0)
        self.assertFalse(self.mark.exists())
        self.quiet()
        self.assertFalse(self.holds())

    def test_a_scrub_also_makes_it_due(self) -> None:
        scrub.run_scrub(self.home, "no such text", yes=True, wait_s=0)
        self.assertFalse(self.mark.exists())

    def test_a_stop_directly_after_a_replay(self) -> None:
        interrupt_erasure(self.home, TID)
        with (
            mock.patch.object(
                tombstones,
                "require_current_tombstones",
                side_effect=KeyboardInterrupt,
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            store_maint.finish_erasure(self.home, None)
        self.assertFalse(self.mark.exists())

    def test_a_record_that_fails_does_not_repeat_the_vacuum(self) -> None:
        self.mark.unlink()
        self.mark.symlink_to(self.home / "missing")
        self.quiet()
        self.assertFalse(self.holds())
        wait = self.serve.cleaner.next_try - time.monotonic()
        self.assertGreater(wait, PATIENCE_S / 2)

    def test_compact_makes_the_record(self) -> None:
        self.mark.unlink()
        code = cli_maint.compact(Namespace(), self.env, self.home, {})[0]
        self.assertEqual((code, self.mark.exists()), (0, True))
