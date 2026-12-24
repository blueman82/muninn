"""A background commit that meets a long read gives way to other readers."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from typing import Any
from unittest import mock

from muninn import cli_serve, ingest, review_db, review_learner, store
from tests.learner_run_support import LearnerRunCase, item
from tests.test_classify import user_msg

OWNER = "use zebra storage"
IDS = ("0000-a", "0000-b", "0000-c")


class BusyCase(LearnerRunCase):
    """Hold a read open while a background writer commits."""

    def setUp(self) -> None:
        super().setUp()
        for module in (cli_serve, review_db):
            self.enterContext(mock.patch.object(module, "COMMIT_WAIT_MS", 50))

    def reader(self) -> sqlite3.Connection:
        """Open a read that keeps each commit out until it closes."""
        conn = store.connect_ro(store.db_path(self.home))
        self.addCleanup(conn.close)
        conn.execute("BEGIN")
        conn.execute("SELECT count(*) FROM source").fetchone()
        return conn

    def read_at_once(self) -> None:
        """Fail unless a new reader gets the store with no wait."""
        path = store.db_path(self.home).absolute().as_uri() + "?mode=ro"
        conn = sqlite3.connect(path, uri=True)
        self.addCleanup(conn.close)
        conn.execute("PRAGMA busy_timeout=0")
        conn.execute("SELECT count(*) FROM source").fetchone()


class PassTests(BusyCase):
    """The index pass of the poller."""

    def setUp(self) -> None:
        super().setUp()
        paths = [self.session(ident, "hello", "hi") for ident in IDS]
        self.run_ingest()
        for path in paths:
            self.append(path, [user_msg(3, "more")])
        self.poller = cli_serve._Poller(self.home, self.env, 60.0)
        self.addCleanup(self.poller.close)

    def count(self) -> int:
        """Count the stored events."""
        return self.value("SELECT count(*) FROM event_row")

    def lines(self) -> list[dict[str, Any]]:
        """Return the lines of the poller log."""
        text = (self.home / "poller.log").read_text()
        return [json.loads(line) for line in text.splitlines()]

    def test_busy_commit_ends_the_pass_and_frees_the_readers(self) -> None:
        before = self.count()
        long_read = self.reader()
        with mock.patch.object(
            ingest, "_write", wraps=ingest._write
        ) as written:
            self.poller.step()
        self.assertEqual(written.call_count, 1)
        self.assertEqual(self.poller.skipped, 1)
        self.read_at_once()
        self.assertEqual(self.count(), before)
        long_read.close()
        self.poller.step()
        self.assertEqual(self.count(), before + len(IDS))
        (line,) = self.lines()
        self.assertEqual(
            (line["files_changed"], line["failed"], line["busy_skips"]),
            (len(IDS), 0, 1),
        )
        self.assertNotIn("exc", line)

    def test_a_commit_waits_longer_after_many_busy_passes(self) -> None:
        waits: list[int] = []
        real = ingest.ingest

        def note(conn: sqlite3.Connection, *args: Any, **kw: Any) -> Any:
            waits.append(conn.execute("PRAGMA busy_timeout").fetchone()[0])
            return real(conn, *args, **kw)

        long_read = self.reader()
        with mock.patch.object(ingest, "ingest", note):
            for _ in range(cli_serve.PATIENT_AFTER + 1):
                self.poller.step()
            long_read.close()
            self.poller.step()
            self.poller.step()
        short = [50] * cli_serve.PATIENT_AFTER
        self.assertEqual(waits, [*short, 150, 150, 50])

    def test_failed_source_keeps_its_error_name(self) -> None:
        with mock.patch.object(
            ingest, "_write", side_effect=KeyError("SECRET")
        ):
            self.poller.step()
        (line,) = self.lines()
        self.assertEqual((line["failed"], line["exc"]), (len(IDS), "KeyError"))
        self.assertNotIn("SECRET", json.dumps(line))


class LearnerTests(BusyCase):
    """The writes of a learning run."""

    def setUp(self) -> None:
        super().setUp()
        self.set_plan(items=[item("Use zebra storage.", 2, OWNER)])
        self.queue(OWNER, "ok")
        self.learner = review_learner.Learner(self.home)

    def read_before(self, name: str) -> list[sqlite3.Connection]:
        """Start one long read just before the first call of a function."""
        real: Callable[..., Any] = getattr(review_learner, name)
        held: list[sqlite3.Connection] = []

        def call(*args: Any) -> Any:
            if not held:
                held.append(self.reader())
            return real(*args)

        self.enterContext(mock.patch.object(review_learner, name, call))
        return held

    def finish(self) -> None:
        """Tick after the wait and check that one run made one result."""
        self.learner._resume_at = 0.0
        self.learner.tick(time.time() + 10)
        found = [
            tuple(row)
            for row in self.conn.execute("SELECT outcome FROM review_attempt")
        ]
        self.assertEqual(found, [("completed",)])
        self.assertEqual(self.value("SELECT count(*) FROM review_receipt"), 1)
        self.assertEqual(self.sentences(), ["Use zebra storage."])
        self.assertEqual(len(self.runs()), 1)

    def test_busy_store_leaves_no_claimed_attempt(self) -> None:
        held = self.read_before("admit_owners")
        self.learner.tick(time.time())
        self.assertEqual(self.value("SELECT count(*) FROM review_attempt"), 0)
        self.assertEqual(
            self.value("SELECT state FROM review_request"), "pending"
        )
        self.read_at_once()
        held[0].close()
        self.finish()

    def test_busy_store_in_the_final_save_repeats_only_the_save(self) -> None:
        held = self.read_before("commit_review")
        self.learner.tick(time.time())
        self.assertEqual(self.value("SELECT count(*) FROM review_receipt"), 0)
        self.read_at_once()
        held[0].close()
        self.finish()

    def test_a_turn_with_no_change_waits_for_no_reader(self) -> None:
        self.reader()
        with review_db.database(self.home) as conn:
            conn.execute("UPDATE source SET status='active' WHERE id<0")
        with (
            self.assertRaises(sqlite3.OperationalError),
            review_db.database(self.home) as conn,
        ):
            conn.execute("UPDATE source SET status='active'")

    def test_a_tick_with_no_work_waits_for_no_reader(self) -> None:
        self.finish()
        self.reader()
        self.learner.tick(time.time() + 20)
        self.assertEqual(self.learner._resume_at, 0.0)

    def test_no_new_try_directly_after_a_busy_commit(self) -> None:
        self.read_before("admit_owners")
        self.learner.tick(time.time())
        with mock.patch.object(review_learner, "load") as load:
            self.learner.tick(time.time())
            load.assert_not_called()
            self.learner._resume_at = 0.0
            load.side_effect = ValueError
            self.learner.tick(time.time())
            load.assert_called_once()
