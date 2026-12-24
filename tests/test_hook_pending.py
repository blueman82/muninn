"""A hook only writes a note, and the poller captures after its pass."""

from __future__ import annotations

import os
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest import mock

from muninn import (
    cli_serve,
    cursor_import,
    erase,
    hook_learn,
    hook_pending,
    obs,
    review_settings,
    store,
)
from tests.ingest_support import TID
from tests.notes_support import NEW, NotesCase
from tests.test_classify import user_msg

SQL = "SELECT id,state FROM review_request"


class HookPendingTests(NotesCase):
    """The hook command and the poller step, with a store."""

    def test_the_hook_opens_no_store_and_takes_no_lock(self) -> None:
        with (
            mock.patch.object(store, "writer_lock") as lock,
            mock.patch.object(store, "connect_rw") as write,
            mock.patch.object(store, "connect_ro") as read,
        ):
            self.assertEqual(self.hook(), {})
        for opened in (lock, write, read):
            opened.assert_not_called()
        (path,) = self.files()
        self.assertNotIn("zebra", path.read_text())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.folder.stat().st_mode), 0o700)
        self.assertTrue(obs._unexpected_files(self.home)["ok"])

    def test_the_poller_captures_with_the_last_message(self) -> None:
        self.append(self.path, [user_msg(9, "the last words")])
        self.hook()
        self.step()
        self.assertEqual(self.windows()[-1][1], 4)
        self.assertEqual(self.files(), [])
        (found,) = self.logs("review_enqueued")
        self.assertIs(found["accepted"], True)

    def test_a_new_session_is_captured_after_its_first_pass(self) -> None:
        self.hook(payload=self.new_session())
        self.step()
        self.assertGreater(len(self.windows()), 0)
        self.assertEqual(self.files(), [])

    def test_a_hook_during_the_pass_waits_for_the_next_one(self) -> None:
        real = cli_serve.ingest.ingest

        def late(*args: Any, **kwargs: Any) -> Any:
            stats = real(*args, **kwargs)
            self.append(self.path, [user_msg(9, "after the pass")])
            self.hook()
            return stats

        with mock.patch.object(cli_serve.ingest, "ingest", late):
            self.step()
        self.assertEqual((len(self.files()), self.windows()), (1, []))
        self.step()
        self.assertEqual(self.windows()[-1][1], 4)

    def test_a_reader_gets_five_seconds_between_two_tries(self) -> None:
        self.hook()
        poller = self.poller()
        clock = self.enterContext(
            mock.patch.object(hook_pending.time, "monotonic", return_value=9.0)
        )
        real = hook_learn.capture_boundary
        with mock.patch.object(
            hook_learn, "capture_boundary", side_effect=real
        ) as tried:
            with self.reader():
                self.step(poller)
                poller._review_tick()
                clock.return_value = 13.9
                poller._review_tick()
            self.assertEqual((tried.call_count, len(self.files())), (1, 1))
            poller._review_tick()
            self.assertEqual(tried.call_count, 1)
            clock.return_value = 14.0
            poller._review_tick()
        self.assertEqual(self.windows(), [(1, 2), (3, 3)])
        # The refused try is not a loss, so the log holds only the capture.
        (found,) = self.logs("review_enqueued")
        self.assertIs(found["accepted"], True)

    def test_a_session_without_a_transcript_is_not_a_loss(self) -> None:
        gone = self.payload() | {"session_id": NEW}
        gone["transcript_path"] = str(self.path.with_name("gone.jsonl"))
        self.hook(payload=gone)
        self.step()
        (found,) = self.logs("review_enqueued")
        self.assertIs(found["accepted"], False)
        self.assertEqual(found["error_code"], "source_unavailable")
        self.assertNotIn("recovery_gaps", found)
        self.assertEqual(self.files(), [])

    def test_a_request_that_no_longer_fits_is_logged_as_lost(self) -> None:
        self.hook()
        self.path.write_bytes(b"{}\n")
        self.step()
        self.assertEqual((self.files(), self.windows()), ([], []))
        (found,) = self.logs("review_enqueued")
        self.assertIs(found["accepted"], False)
        self.assertEqual(found["recovery_gaps"], 1)

    def test_two_events_and_a_repeat_give_one_set_of_requests(self) -> None:
        self.hook("pre-compact", self.payload("PreCompact"))
        self.hook()
        self.hook()
        self.step()
        self.assertEqual(self.windows(), [(1, 2), (3, 3)])
        self.step()
        self.assertEqual(self.windows(), [(1, 2), (3, 3)])
        self.assertEqual(self.files(), [])

    def test_a_kill_during_the_capture_keeps_the_note(self) -> None:
        self.hook()
        with (
            mock.patch.object(
                hook_learn, "capture_boundary", side_effect=KeyboardInterrupt
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.step()
        self.step()
        self.assertEqual(self.windows(), [(1, 2), (3, 3)])

    def test_learning_off_writes_no_note_and_removes_the_others(self) -> None:
        self.hook()
        review_settings.save(self.home, review_settings.Settings())
        self.hook()
        self.assertEqual(len(self.files()), 1)
        self.step()
        self.assertEqual((self.files(), self.windows()), ([], []))
        self.assertEqual(self.logs("review_enqueued"), [])

    def test_an_erase_forgets_a_session_that_is_not_stored(self) -> None:
        self.hook(payload=self.new_session())
        self.failed_cursor()
        self.hook()
        self.assertEqual(len(self.files()), 3)
        for ident in (NEW, "active"):
            erase.run_erase(self.home, session=ident, env=self.env)
        (left,) = self.files()
        self.assertIn(TID, left.read_text())

    def test_a_note_left_by_an_erase_brings_nothing_back(self) -> None:
        self.hook("pre-compact", self.cursor_payload(), "cursor")
        self.step()
        self.failed_cursor()
        self.hook()
        with mock.patch.object(Path, "unlink", side_effect=PermissionError):
            for ident in (TID, "active"):
                hook_pending.forget(
                    self.home, [("codex", ident), ("cursor", ident)]
                )
        with mock.patch.object(erase, "forget"):
            for ident in (TID, "active"):
                erase.run_erase(self.home, session=ident, env=self.env)
        self.assertEqual(len(self.files()), 2)
        # The erase keeps the closed request, without its text.
        kept = [tuple(row) for row in self.conn.execute(SQL)]
        self.assertEqual([row[1] for row in kept], ["cancelled"])
        self.step()
        self.assertEqual(self.files(), [])
        self.assertEqual([tuple(r) for r in self.conn.execute(SQL)], kept)
        for table in ("source", "event"):
            count = self.conn.execute(f"SELECT count(*) FROM {table}")
            self.assertEqual(count.fetchone()[0], 0, table)

    def test_no_room_is_logged_as_a_loss(self) -> None:
        with mock.patch.object(hook_pending, "_MAX_FILES", 1):
            self.hook()
            self.hook()
        with mock.patch.object(hook_pending, "_MAX_BYTES", 9):
            self.hook()
        self.assertEqual(len(self.files()), 1)
        errors = [r.get("error") for r in self.logs("hook session-end")]
        self.assertEqual(errors, [None, "unavailable", "unavailable"])
        gaps = [r["recovery_gaps"] for r in self.logs("review_enqueued")]
        self.assertEqual(gaps, [1, 1])

    def test_a_note_that_never_works_goes_away_after_a_day(self) -> None:
        self.hook()
        (path,) = self.files()
        half = self.folder / f".{1:032x}.json.half"
        half.touch()
        os.utime(path, (1, 1))
        poller = self.poller()
        with mock.patch.object(
            hook_learn,
            "capture_boundary",
            return_value=hook_learn.HookCapture(False, (), "unavailable"),
        ):
            # The time without a poller does not count for the day.
            self.step(poller)
            self.assertEqual(set(self.files()), {path, half})
            poller.notes._started -= 90_000
            os.utime(half, (1, 1))
            self.step(poller)
        self.assertEqual(self.files(), [])
        (found,) = self.logs("review_enqueued")
        self.assertEqual(found["recovery_gaps"], 1)

    def test_a_kill_during_the_cursor_import_leaves_the_note(self) -> None:
        payload = self.cursor_payload()
        with (
            mock.patch.object(
                cursor_import, "run", side_effect=KeyboardInterrupt
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.hook("pre-compact", payload, "cursor")
        self.step()
        self.assertEqual(self.windows("cursor")[-1][1], 1)

    def test_the_poller_uses_the_cursor_paths_of_the_hook(self) -> None:
        payload = self.cursor_payload()
        other = self.tmp / "other"
        other.mkdir()
        payload["workspace_roots"] = [str(self.tmp), str(other)]
        for number, failure in enumerate((None, sqlite3.OperationalError)):
            self.env |= {
                "MUNINN_CURSOR_DB": str(self.tmp / "cursor.vscdb"),
                "CURSOR_PROJECT_DIR": str(self.tmp),
            }
            self.chat(number + 1)
            real = cursor_import.run
            with mock.patch.object(
                cursor_import, "run", side_effect=failure or real
            ):
                self.hook("pre-compact", payload, "cursor")
            del self.env["MUNINN_CURSOR_DB"], self.env["CURSOR_PROJECT_DIR"]
            self.step()
            self.assertEqual(self.windows("cursor")[-1][1], number + 1)
        self.assertEqual(self.files(), [])

    def test_a_compacted_chat_that_is_absent_is_tried_again(self) -> None:
        payload = self.cursor_payload()
        with closing(sqlite3.connect(self.tmp / "cursor.vscdb")) as conn, conn:
            conn.execute("DELETE FROM cursorDiskKV")
        self.hook("pre-compact", payload, "cursor")
        self.step()
        self.assertEqual(len(self.files()), 1)
        self.chat(2)
        self.step()
        self.assertEqual(self.windows("cursor")[-1][1], 2)

    def test_a_cursor_import_is_not_repeated(self) -> None:
        payload = self.cursor_payload()
        self.assertEqual(self.hook("pre-compact", payload, "cursor"), {})
        self.assertEqual(self.windows("cursor"), [])
        with mock.patch.object(cursor_import, "run") as again:
            self.step()
        again.assert_not_called()
        self.assertEqual(self.windows("cursor")[-1][1], 1)

    def test_a_failed_cursor_import_is_repeated_as_promised(self) -> None:
        message = self.failed_cursor()["user_message"]
        self.assertTrue(message.endswith("Muninn will try again."), message)
        self.chat(3)
        # The import would keep new readers out while it waits for this one.
        with self.reader(), mock.patch.object(cursor_import, "run") as run:
            self.step()
        run.assert_not_called()
        self.assertEqual(len(self.files()), 1)
        self.step()
        self.assertEqual(self.windows("cursor")[-1][1], 3)
        self.assertEqual(self.files(), [])

    def test_no_new_try_is_promised_without_a_note(self) -> None:
        review_settings.save(self.home, review_settings.Settings())
        message = self.failed_cursor()["user_message"]
        self.assertNotIn("again", message)
        self.assertEqual(self.files(), [])

    def test_a_cursor_chat_that_cannot_be_imported_is_a_loss(self) -> None:
        self.failed_cursor()
        (self.tmp / "cursor.vscdb").unlink()
        poller = self.poller()
        poller.notes._started = 1
        os.utime(self.files()[0], (1, 1))
        self.step(poller)
        (found,) = self.logs("review_enqueued")
        self.assertEqual(found["recovery_gaps"], 1)
        self.assertEqual(self.files(), [])
