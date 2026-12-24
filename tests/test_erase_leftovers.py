"""An erase finds a leftover in each place, with one read of the store.

Synthetic Codex rollouts and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import random
import sqlite3
import zlib
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from unittest import mock

from muninn import erase, erase_residue, store, store_maint, store_text
from tests.cli_support import CliCase

ONE = "11111111-1111-4111-8111-111111111111"
TWO = "22222222-2222-4222-8222-222222222222"
THREE = "33333333-3333-4333-8333-333333333333"
GONE = [f"quokka sentence number {n} of the erased one" for n in range(6)]
KEPT = [f"wombat sentence number {n} of the kept one" for n in range(3)]
SAMPLE = GONE[4].encode()
PLACES = (
    "stray",
    "review-prompts/stray",
    "muninn.sqlite-journal",
    "muninn.sqlite-wal",
    f"{store.RECOVERY_PREFIX}1",
)


class LeftoverTests(CliCase):
    """Plant one erased sentence and erase its session."""

    def setUp(self) -> None:
        super().setUp()
        self.session(ONE, *GONE)
        self.session(TWO, *KEPT)
        self.assertEqual(self.muninn("ingest")[0], 0)

    def run_erase(
        self, *selector: str, files: tuple[str, ...] = (), data: bytes = SAMPLE
    ) -> dict[str, object]:
        """Erase, with files that appear directly before the file scan."""
        scan = erase_residue.residue_scan

        def planted(home: Path, needles: list[bytes]) -> list[str]:
            for name in files:
                (home / name).parent.mkdir(exist_ok=True)
                (home / name).write_bytes(b"\0x" + data + b"y\0")
            return scan(home, needles)

        with mock.patch.object(erase, "residue_scan", planted):
            code, out, _ = self.muninn("erase", "--yes", *selector)
        self.assertEqual(code, 0, out)
        return out

    def test_a_leftover_in_each_file_is_found(self) -> None:
        for kind, value, text in (
            ("--match", GONE[4], SAMPLE),
            ("--session", ONE, GONE[3].encode()),
        ):
            with self.subTest(kind):
                out = self.run_erase(kind, value, files=PLACES, data=text)
                self.assertEqual(out["residue"], sorted(PLACES))
                for name in PLACES:
                    (self.home / name).unlink(missing_ok=True)

    def plant_in_store(self) -> None:
        """Put the sentences in unused pages of the store file."""
        with closing(store.connect_rw(store.db_path(self.home))) as conn:
            conn.execute("PRAGMA secure_delete=OFF")
            conn.execute("CREATE TABLE junk(x)")
            conn.execute(
                "INSERT INTO junk VALUES (?)", (" ".join(GONE * 500),)
            )
            conn.execute("DROP TABLE junk")

    def stopped_vacuum(self, *argv: str) -> dict[str, object]:
        """Run a command whose vacuum stops, and check its answer."""
        code, out, err = self.muninn(*argv, "--yes")
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(out["residue"], ["muninn.sqlite"])
        self.assertIn("the poller clears it later", out["residue_note"])
        with closing(store.connect_ro(store.db_path(self.home))) as conn:
            rows = conn.execute(
                "SELECT count(*) FROM event WHERE text = ?", (GONE[4],)
            ).fetchone()
        self.assertEqual(rows[0], 0)
        return out

    def test_a_leftover_in_the_store_goes_with_one_command(self) -> None:
        for argv in (
            ("scrub", GONE[1]),
            ("erase", "--match", GONE[2]),
            ("erase", "--event", f"codex:{ONE}:5.1"),
            ("erase", "--session", ONE),
        ):
            with self.subTest(argv[:2]):
                self.plant_in_store()
                self.assertIn(GONE[1].encode(), self.store_bytes())
                code, out, _ = self.muninn(*argv, "--yes")
                self.assertEqual((code, out["residue"]), (0, 0), out)
                self.assertNotIn("residue_note", out)

    def store_bytes(self) -> bytes:
        """Return the store file."""
        return store.db_path(self.home).read_bytes()

    def test_a_row_that_moved_goes_from_its_first_position(self) -> None:
        """A usual delete moves other rows and keeps their old bytes."""
        words = random.Random(5)
        texts = [
            f"mark{n:03d} " * (8 + words.randrange(50)) for n in range(400)
        ]
        self.session(THREE, *texts)
        self.muninn("ingest")
        moved: list[str] = []
        with closing(store.connect_rw(store.db_path(self.home))) as conn:
            conn.execute("PRAGMA synchronous=OFF")
            words.shuffle(texts)
            while texts and not moved:
                conn.execute("BEGIN")
                for _ in range(20):
                    conn.execute(
                        "DELETE FROM event WHERE text = ?", (texts.pop(),)
                    )
                conn.execute("COMMIT")
                data = self.store_bytes()
                moved = [t for t in texts if data.count(t.encode()) > 1]
        self.assertTrue(moved, "no row moved")
        code, out, _ = self.muninn("erase", "--yes", "--match", moved[0])
        self.assertEqual((code, out["events"], out["residue"]), (0, 1, 0))
        self.assertNotIn(moved[0].encode(), self.store_bytes())

    def test_a_full_disk_does_not_stop_the_erase(self) -> None:
        self.plant_in_store()
        with mock.patch("shutil.disk_usage") as disk:
            disk.return_value.free = 1
            out = self.stopped_vacuum("erase", "--session", ONE)
        self.assertIn("bytes free, have 1", str(out["residue_note"]))

    def test_an_active_read_does_not_stop_the_erase(self) -> None:
        """The read starts after the commit of the erase."""
        self.plant_in_store()
        scan, vacuum = erase_residue.residue_scan, store_maint.vacuum
        with closing(sqlite3.connect(store.db_path(self.home))) as reader:

            def read(home: Path, needles: list[bytes]) -> list[str]:
                reader.execute("BEGIN")
                reader.execute("SELECT count(*) FROM scope").fetchone()
                return scan(home, needles)

            def short(conn: sqlite3.Connection, home: Path) -> None:
                conn.execute("PRAGMA busy_timeout=50")
                vacuum(conn, home)

            with (
                mock.patch.object(erase, "residue_scan", read),
                mock.patch.object(store_maint, "vacuum", short),
            ):
                out = self.stopped_vacuum("erase", "--session", ONE)
        self.assertIn("a read is active", str(out["residue_note"]))

    def test_a_vacuum_that_fails_does_not_stop_the_scrub(self) -> None:
        self.plant_in_store()
        error = sqlite3.OperationalError("disk I/O error")
        with mock.patch.object(store_maint, "vacuum", side_effect=error):
            self.stopped_vacuum("scrub", GONE[4])

    def test_the_answer_is_that_of_the_second_scan(self) -> None:
        """A vacuum that does not remove the text runs one time."""
        self.plant_in_store()
        with mock.patch.object(store_maint, "vacuum") as vacuum:
            out = self.run_erase("--session", ONE)
        vacuum.assert_called_once()
        self.assertEqual(out["residue"], ["muninn.sqlite"])

    def test_no_vacuum_without_a_leftover_in_the_store(self) -> None:
        with mock.patch.object(store_maint, "vacuum") as vacuum:
            self.run_erase("--match", GONE[4], files=("stray",))
            self.muninn("scrub", GONE[2], "--yes")
            self.assertEqual(self.run_erase("--session", ONE)["residue"], 0)
        vacuum.assert_not_called()

    def test_a_compressed_line_is_found_for_a_match(self) -> None:
        body = zlib.compress(b'{"left":"' + SAMPLE + b'"}')
        real = erase_residue.vocab_left

        def planted(
            conn: sqlite3.Connection, rare: dict[str, set[str]]
        ) -> int:
            conn.execute(
                "INSERT INTO raw_line(key, body) VALUES ('k', ?)", (body,)
            )
            return real(conn, rare)

        with mock.patch.object(erase, "vocab_left", planted):
            out = self.run_erase("--match", GONE[4])
        self.assertEqual(out["residue"], ["raw_line:1"])

    def test_a_sample_in_a_kept_row_is_not_looked_for(self) -> None:
        with closing(store.connect_rw(store.db_path(self.home))) as conn:
            conn.execute(
                "INSERT INTO raw_line(key, body) VALUES ('k', ?)",
                (zlib.compress(b"x" + SAMPLE),),
            )
            conn.execute(
                "INSERT INTO source_line SELECT s.id, 99, r.id FROM source s,"
                " raw_line r WHERE s.thread_id = ? AND r.key = 'k'",
                (TWO,),
            )
            conn.execute(
                "INSERT INTO knowledge(id, current_revision, state,"
                " retracted_reason) VALUES ('K_1', 1, 'retracted', ?)",
                (GONE[2],),
            )
        out = self.run_erase(
            "--session", ONE, files=("stray",), data=SAMPLE + GONE[2].encode()
        )
        self.assertEqual((out["needles"], out["residue"]), (4, 0))
        self.assertEqual(self.run_erase("--session", TWO)["needles"], 3)

    def test_the_store_is_read_one_time_for_all_samples(self) -> None:
        reads: list[int] = []
        real = store_text.raw_lines

        def lines(conn: sqlite3.Connection) -> Iterator[tuple[int, bytes]]:
            reads.append(1)
            return real(conn)

        with mock.patch.object(store_text, "raw_lines", lines):
            out = self.run_erase("--session", ONE)
        self.assertEqual((out["needles"], len(reads)), (6, 1))
