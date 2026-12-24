"""Doctor checks all of the store and keeps no writer out."""

from __future__ import annotations

import sqlite3
import subprocess
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest import mock

from muninn import cli, erase, obs, store, store_check, tombstones
from muninn.store_maint import maintenance_connection
from tests.cli_support import CliCase, fake_run
from tests.test_ingest import TID


class StoreCheckTests(CliCase):
    """The ``quick_check`` of doctor on a private copy."""

    def setUp(self) -> None:
        super().setUp()
        self.session(TID, "hello", "hi")
        self.assertEqual(self.muninn("ingest")[0], 0)
        self.path = store.db_path(self.home)
        self.copy = self.home / f"{store.RECOVERY_PREFIX}check"

    def report(
        self, run: Callable[..., object] | None = None
    ) -> tuple[int, bool | None, dict[str, Any]]:
        """Run doctor and return its exit code, verdict and checks."""
        with mock.patch.object(cli.obs, "run", run or fake_run()):
            code, out, _ = self.muninn("doctor")
        names = [c["check"] for c in out["checks"]]
        names = [n for n in names if n != "store_readable"]
        self.assertEqual(len(names), len(set(names)))
        self.assertFalse(self.copy.exists())
        return code, out["ok"], {c["check"]: c for c in out["checks"]}

    def during(self, action: Callable[[], object], sql: str) -> list[int]:
        """Run an action one time while the copy runs a statement."""
        calls: list[int] = []
        real = store_check._open_copy

        def opened(live: sqlite3.Connection, home: Path) -> sqlite3.Connection:
            copy = real(live, home)

            def trace(text: str) -> None:
                if sql in text and not calls:
                    calls.append(1)
                    action()

            copy.set_trace_callback(trace)
            return copy

        self.enterContext(mock.patch.object(store_check, "_STEPS", 1))
        self.enterContext(mock.patch.object(store_check, "_open_copy", opened))
        return calls

    def erase(self) -> None:
        """Start an erase that does not wait for the check of this test."""
        with (
            mock.patch.object(store_check, "_STOP_WAIT_S", 0),
            self.assertRaises(store.BusyError),
            maintenance_connection(self.home, wait_s=0),
        ):
            pass

    def damage(self, path: Path) -> None:
        """Clear the number of cells in one used index page."""
        with closing(sqlite3.connect(path)) as conn:
            size = conn.execute("PRAGMA page_size").fetchone()[0]
            page = conn.execute(
                "SELECT rootpage FROM sqlite_schema WHERE name='event_cwd'"
            ).fetchone()[0]
        with path.open("r+b") as handle:
            handle.seek((page - 1) * size + 3)
            handle.write(bytes(2))

    def test_a_writer_commits_during_the_check(self) -> None:
        def write() -> None:
            self.assertFalse(self.copy.exists())
            with (
                store.writer_lock(self.home, wait_s=0),
                closing(store.connect_rw(self.path)) as conn,
            ):
                conn.execute("PRAGMA busy_timeout=0")
                conn.execute("UPDATE source SET status = status")

        for sql in ("quick_check", "FROM review_attempt"):
            calls = self.during(write, sql)
            _, _, checks = self.report()
            self.assertEqual(calls, [1], sql)
            self.assertIs(checks["quick_check"]["ok"], True)

    def test_an_erase_waits_for_the_copy_and_stops_the_check(self) -> None:
        calls = self.during(self.erase, "quick_check")
        _, _, checks = self.report()
        self.assertEqual(calls, [1])
        self.assertIsNone(checks["quick_check"]["ok"])
        self.assertEqual(
            checks["quick_check"]["detail"],
            "not checked: stopped before the end",
        )
        self.assertIn("review_backlog", checks)
        with maintenance_connection(self.home, wait_s=0):
            pass

    def test_no_check_starts_during_an_erase(self) -> None:
        with maintenance_connection(self.home, wait_s=0):
            lock = store.writer_lock
            with mock.patch.object(
                store_check.store,
                "writer_lock",
                lambda home: lock(home, wait_s=0),
            ):
                live = store.connect_ro(self.path)
                self.addCleanup(live.close)
                with (
                    self.assertRaisesRegex(
                        store_check.NotCheckedError, "BusyError"
                    ),
                    store_check.private_copy(live, self.home),
                ):
                    pass

    def test_a_stop_before_the_last_check_reads_no_live_store(self) -> None:
        calls = self.during(self.erase, "FROM review_attempt")
        _, _, checks = self.report()
        self.assertEqual(calls, [1])
        for name in ("review_health", "quick_check"):
            self.assertIsNone(checks[name]["ok"])
        self.assertNotIn("review_backlog", checks)

    def test_an_error_in_an_early_check_does_not_hide_the_verdict(
        self,
    ) -> None:
        self.damage(self.path)
        error = sqlite3.DatabaseError("SECRET")
        checks = (obs._journal_mode, mock.Mock(side_effect=error))
        for name, value in (
            ("_STORE_CHECKS", checks),
            ("review_checks", mock.Mock(side_effect=error)),
        ):
            with mock.patch.object(obs, name, value):
                code, ok, found = self.report()
            self.assertEqual((code, ok), (1, False))
            self.assertIs(found["store_readable"]["ok"], False)
            self.assertIs(found["quick_check"]["ok"], False)

    def test_no_copy_is_not_a_good_store(self) -> None:
        with mock.patch.object(store_check, "_clone", side_effect=OSError):
            code, ok, checks = self.report()
            with mock.patch.object(cli.obs, "run", fake_run()):
                _, out, _ = self.muninn("doctor", "--pretty")
        self.assertEqual((code, ok), (0, None))
        self.assertIn("did not finish", out["note"])
        for name in ("review_health", "quick_check"):
            self.assertIsNone(checks[name]["ok"])
            self.assertIn("not checked", checks[name]["detail"])
        self.assertIn("db_size", checks)
        self.assertNotIn("review_backlog", checks)

    def test_only_the_full_check_opens_the_verdict(self) -> None:
        no_tool = subprocess.CompletedProcess([], 127, b"", b"")
        code, ok, checks = self.report(lambda _: no_tool)
        self.assertIsNone(checks["launchd_job"]["ok"])
        self.assertEqual((code, ok), (0, True))

    def test_an_error_is_stronger_than_an_open_check(self) -> None:
        (self.home / "stray").touch(0o600)
        with mock.patch.object(store_check, "_clone", side_effect=OSError):
            code, ok, checks = self.report()
        self.assertIsNone(checks["quick_check"]["ok"])
        self.assertEqual((code, ok), (1, False))

    def test_a_store_in_another_journal_mode_is_an_error(self) -> None:
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
        code, ok, checks = self.report()
        self.assertEqual((code, ok), (1, False))
        self.assertEqual(checks["journal_mode"]["detail"], "wal")
        self.assertIsNone(checks["quick_check"]["ok"])

    def test_a_half_done_write_is_not_copied(self) -> None:
        with closing(store.connect_ro(self.path)) as live:
            # A writer that stopped leaves a journal like this.
            (self.home / "muninn.sqlite-journal").write_bytes(b"x" * 1024)
            with (
                self.assertRaisesRegex(
                    store_check.NotCheckedError, "OperationalError"
                ),
                store_check.private_copy(live, self.home),
            ):
                pass

    def test_damage_is_an_error_and_a_leftover_copy_goes_away(self) -> None:
        self.damage(self.path)
        self.copy.write_bytes(b"left by a process that stopped")
        self.copy.chmod(0o600)
        code, ok, checks = self.report()
        found = checks["quick_check"]
        self.assertEqual((code, ok, found["ok"]), (1, False, False))
        self.assertEqual(found["level"], "error")

    def test_damage_that_stops_sqlite_is_an_error(self) -> None:
        real = store_check._clone

        def clone(source: Path, target: Path) -> None:
            real(source, target)
            with target.open("r+b") as handle:
                handle.write(bytes(100))

        with mock.patch.object(store_check, "_clone", clone):
            code, _, checks = self.report()
        self.assertEqual(code, 1)
        self.assertEqual(checks["quick_check"]["detail"], "SQLITE_NOTADB")

    def test_damage_that_stops_the_copy_is_an_error(self) -> None:
        error = sqlite3.DatabaseError("SECRET")
        with mock.patch.object(store_check, "_open_copy", side_effect=error):
            code, ok, checks = self.report()
        self.assertEqual((code, ok), (1, False))
        self.assertEqual(checks["store_readable"]["detail"], "DatabaseError")

    def test_an_erase_removes_a_leftover_copy(self) -> None:
        self.copy.write_bytes(b"left by a process that stopped")
        with maintenance_connection(self.home, wait_s=0):
            self.assertFalse(self.copy.exists())

    def test_a_later_end_of_an_erase_stops_the_check(self) -> None:
        with (
            mock.patch.object(erase, "append_tombstones", self.crash),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.muninn("erase", "--yes", "--match", "hello")
        with (
            closing(store.connect_ro(self.path)) as live,
            closing(store.connect_rw(self.path)) as conn,
            mock.patch.object(store_check, "_STOP_WAIT_S", 0),
        ):
            with (
                store_check.private_copy(live, self.home),
                self.assertRaises(store.BusyError),
            ):
                tombstones.reapply_tombstones(conn, self.home)
            self.assertGreater(
                tombstones.reapply_tombstones(conn, self.home), 0
            )

    def crash(self, home: Path, rows: list[tombstones.TombstoneRow]) -> None:
        """Record the erase, then stop before it changes the store."""
        tombstones.append_tombstones(home, rows)
        raise KeyboardInterrupt
