"""The residue of an erase names each leftover, and no kept text.

Synthetic Codex rollouts and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import zlib
from collections.abc import Callable, Generator
from contextlib import closing, contextmanager
from pathlib import Path
from unittest import mock

from muninn import (
    erase,
    erase_bundle,
    erase_bundle_plan,
    erase_collect,
    erase_residue,
    store,
    store_text,
)
from tests.classify_support import codex_meta, reply, user_msg
from tests.cli_support import CliCase
from tests.ingest_support import Record, rollout

ONE = "11111111-1111-4111-8111-111111111111"
TWO = "22222222-2222-4222-8222-222222222222"
TEXT = 'quokka "caf\u00e9"\nline two of the erased text, a long one'
FORMS = {
    "plain": TEXT.encode(),
    "escaped": json.dumps(TEXT, ensure_ascii=False)[1:-1].encode(),
    "escaped ascii": json.dumps(TEXT)[1:-1].encode(),
    "end only": TEXT.encode()[-30:],
}
SELECTORS = (
    ("--session", ONE),
    ("--match", TEXT),
    ("--event", f"codex:{ONE}:2.1"),
)


def twin(text: str) -> Record:
    """Make the second line that Codex writes for a user message."""
    return {
        "timestamp": "2026-01-01T00:00:01Z",
        "type": "event_msg",
        "payload": {"type": "user_message", "message": text},
    }


def no_copies(*_: object, **__: object) -> tuple[()]:
    """Take the place of a search for lines to remove or to change."""
    return ()


@contextmanager
def left_alone() -> Generator[None]:
    """Make an erase miss each raw line with no event."""
    with (
        mock.patch.object(erase_collect, "collect_copies", no_copies),
        mock.patch.object(erase_collect, "plan_changes", no_copies),
    ):
        yield


class ResidueTests(CliCase):
    """Plant one leftover and read the answer of the erase."""

    def load(self, *more: Record, text: str = TEXT) -> None:
        """Ingest one thread with the text, and one thread without it."""
        first = codex_meta("user", ONE, cwd=str(self.repo))
        self.write(rollout(ONE), [first, user_msg(1, text), *more])
        self.session(TWO, "other words of the kept thread")
        self.assertEqual(self.muninn("ingest")[0], 0)

    def erase(
        self,
        *selector: str,
        plant: Callable[[sqlite3.Connection], object] | None = None,
        data: bytes = b"",
    ) -> dict[str, object]:
        """Erase, with a leftover that appears after the commit."""
        scan, commit = erase_residue.residue_scan, erase.vocab_left

        def left(conn: sqlite3.Connection, rare: dict[str, set[str]]) -> int:
            if plant:
                plant(conn)
            return commit(conn, rare)

        def found(home: Path, needles: list[bytes]) -> list[str]:
            if data:
                (home / "stray").write_bytes(b"\0" + data + b"\0")
            return scan(home, needles)

        with (
            mock.patch.object(erase, "vocab_left", left),
            mock.patch.object(erase, "residue_scan", found),
        ):
            code, out, _ = self.muninn("erase", "--yes", *selector)
        self.assertEqual(code, 0, out)
        return out

    def test_each_form_in_a_file_is_found(self) -> None:
        for selector in SELECTORS:
            for name, data in FORMS.items():
                with self.subTest(selector[0], form=name):
                    self.load()
                    out = self.erase(*selector, data=data)
                    self.assertEqual(out["residue"], ["stray"])
                    self.fresh()

    def fresh(self) -> None:
        """Start again with an empty store."""
        shutil.rmtree(self.home)

    def test_a_file_with_no_read_permission_does_not_stop_the_erase(
        self,
    ) -> None:
        """The erase and the scrub are complete, and name the file."""
        self.load()
        locked = self.home / "locked"
        locked.write_bytes(b"x")
        locked.chmod(0)
        out = self.erase("--event", f"codex:{ONE}:2.1")
        self.assertEqual((out["events"], out["residue"]), (1, ["locked"]))
        code, out, _ = self.muninn("scrub", "other words", "--yes")
        self.assertEqual((code, out["residue"]), (0, ["locked"]))

    def test_each_form_in_an_unowned_raw_line_is_found(self) -> None:
        for selector in SELECTORS:
            for name in ("plain", "escaped", "escaped ascii"):
                with self.subTest(selector[0], form=name):
                    self.load()
                    body = zlib.compress(b'{"x":"' + FORMS[name] + b'"}')
                    out = self.erase(
                        *selector,
                        plant=lambda conn, body=body: conn.execute(
                            "INSERT INTO raw_line(key, body)"
                            " VALUES ('k', ?)",
                            (body,),
                        ),
                    )
                    self.assertEqual(out["residue"], ["raw_line:1"])
                    self.assertEqual(out["needles"], 1)
                    self.fresh()

    def test_a_compressed_line_in_a_file_is_found(self) -> None:
        for selector in SELECTORS:
            with self.subTest(selector[0]):
                self.load()
                with closing(store.connect_ro(store.db_path(self.home))) as c:
                    packed = c.execute(
                        "SELECT r.body FROM raw_line r JOIN source_line l"
                        " ON l.raw_id = r.id JOIN source s"
                        " ON s.id = l.source_id WHERE s.thread_id = ?"
                        " AND l.line = 2",
                        (ONE,),
                    ).fetchone()[0]
                out = self.erase(*selector, data=packed)
                self.assertEqual(out["residue"], ["stray"])
                self.fresh()

    def test_a_copy_line_that_stays_is_residue(self) -> None:
        """An erase that misses the copy of a message says so."""
        self.load(twin(TEXT))
        with left_alone():
            out = self.erase("--event", f"codex:{ONE}:2.1")
        self.assertEqual(out["residue"], ["raw_line:1"])
        self.assertEqual(out["needles"], 1)

    def test_a_copy_line_in_a_fork_is_residue(self) -> None:
        """The fork has no event with the text."""
        fork = codex_meta("user", TWO, cwd=str(self.repo))
        payload = fork["payload"]
        assert isinstance(payload, dict)
        payload["forked_from_id"] = ONE
        self.load()
        self.write(rollout(TWO), [fork, twin(TEXT), user_msg(3, "own words")])
        self.muninn("ingest")
        with left_alone():
            out = self.erase("--event", f"codex:{ONE}:2.1")
        self.assertEqual(out["residue"], ["raw_line:1"])

    def test_a_line_that_holds_more_than_the_text_is_residue(self) -> None:
        """No event has the longer text, and a short text is not looked for."""
        for text, count in ((TEXT, ["raw_line:1"]), ("a short text", 0)):
            with self.subTest(text[:3]):
                self.load(twin(f"start {text} end"), text=text)
                with left_alone():
                    out = self.erase("--event", f"codex:{ONE}:2.1")
                self.assertEqual(out["residue"], count)
                self.fresh()

    def test_one_erase_cleans_a_line_that_stays(self) -> None:
        """The line keeps the other message, and no text is left."""
        history = [{"content": [{"text": TEXT}, {"text": "a summary"}]}]
        self.load(
            {"type": "compacted", "payload": {"replacement_history": history}}
        )
        out = self.erase("--event", f"codex:{ONE}:2.1")
        self.assertEqual((out["scrubbed_lines"], out["residue"]), (1, 0))
        with closing(store.connect_ro(store.db_path(self.home))) as conn:
            bodies = [b for _, b in store_text.raw_lines(conn)]
        (line,) = [b for b in bodies if b"a summary" in b]
        self.assertIn(b"[scrubbed]", line)
        self.assertFalse(any(b"quokka" in b for b in bodies))

    def test_the_start_of_the_text_is_residue(self) -> None:
        """Claude also writes the start of a prompt, without line ends."""
        cut = " ".join((TEXT * 9).split())[:200] + "\u2026"
        self.load({"lastPrompt": cut}, text=TEXT * 9)
        with left_alone():
            out = self.erase("--event", f"codex:{ONE}:2.1")
        self.assertEqual(out["residue"], ["raw_line:1"])

    def test_the_start_of_a_kept_message_is_not_residue(self) -> None:
        """The line can belong to the message that stays."""
        same = TEXT.replace("\n", " ") * 3
        self.load({"lastPrompt": same}, reply(3, f"{same} b"), text=same + "a")
        out = self.erase("--event", f"codex:{ONE}:2.1")
        self.assertEqual(out["residue"], 0)

    def test_text_that_a_different_event_has_is_not_residue(self) -> None:
        """A quotation and an equal message are kept text."""
        for text in (TEXT, f"you wrote: {TEXT}"):
            with self.subTest(text[:3]):
                self.load(reply(2, text), twin(text))
                out = self.erase("--event", f"codex:{ONE}:2.1")
                self.assertEqual((out["residue"], out["needles"]), (0, 0))
                self.fresh()

    def test_a_folder_name_is_not_a_copy(self) -> None:
        """The output of a command can equal the folder of the thread."""
        folder = str(self.repo)
        noise: Record = {"type": "event_msg", "payload": {"cwd": folder}}
        self.load(noise, text=folder)
        out = self.erase("--event", f"codex:{ONE}:2.1")
        self.assertEqual(out["residue"], 0)

    def test_a_kept_raw_line_with_the_escaped_text_is_kept(self) -> None:
        """A form that a kept line holds is not looked for."""
        body = b'{"x":"' + FORMS["escaped"] + b'"}'

        def plant(conn: sqlite3.Connection) -> None:
            ident = conn.execute(
                "SELECT id FROM source WHERE thread_id = ?", (TWO,)
            ).fetchone()[0]
            store_text.add_line(conn, ident, 99, body)

        self.load()
        out = self.erase("--session", ONE, plant=plant, data=FORMS["escaped"])
        self.assertEqual((out["residue"], out["needles"]), (0, 1))

    def test_a_match_in_one_origin_ignores_the_other_origins(self) -> None:
        """The text of a different origin is not residue."""
        self.load()
        self.session(TWO, TEXT)
        self.muninn("ingest")
        with closing(store.connect_rw(store.db_path(self.home))) as conn:
            conn.execute(
                "INSERT INTO origin(id, label) VALUES ('0a0a0a0a', 'other')"
            )
            conn.execute(
                "UPDATE source SET origin = '0a0a0a0a' WHERE thread_id = ?",
                (TWO,),
            )
        out = self.erase("--match", TEXT, "--origin", "0a0a0a0a")
        self.assertEqual(out["residue"], 0)


class BundleResidueTests(CliCase):
    """The answer of a bundle erase uses the same check."""

    def bundle(self, name: str) -> Path:
        """Export the store to a new folder."""
        bundle = self.tmp / name
        self.assertEqual(self.muninn("export", "--to", str(bundle))[0], 0)
        return bundle

    def erase(self, bundle: Path, *selector: str) -> object:
        """Erase in the bundle and return the residue."""
        code, out, _ = self.muninn(
            "erase", "--bundle", str(bundle), *selector, "--yes"
        )
        self.assertEqual(code, 0, out)
        return out["residue"]

    def load(self, *more: Record) -> None:
        """Ingest one thread with the text, and one thread without it."""
        first = codex_meta("user", ONE, cwd=str(self.repo))
        self.write(rollout(ONE), [first, user_msg(1, TEXT), *more])
        self.session(TWO, "other words of the kept thread")
        self.muninn("ingest")

    def test_each_form_in_a_bundle_is_found(self) -> None:
        self.load()
        with closing(store.connect_ro(store.db_path(self.home))) as conn:
            packed = conn.execute(
                "SELECT r.body FROM raw_line r JOIN source_line l"
                " ON l.raw_id = r.id JOIN source s ON s.id = l.source_id"
                " WHERE s.thread_id = ? AND l.line = 2",
                (ONE,),
            ).fetchone()[0]
        scan = erase_residue.residue_scan
        for selector in SELECTORS:
            for name, data in {**FORMS, "packed": packed}.items():
                with self.subTest(selector[0], form=name):
                    bundle = self.bundle(f"{selector[0]}{name}")

                    def found(
                        home: Path, needles: list[bytes], data: bytes = data
                    ) -> list[str]:
                        (home / "stray").write_bytes(data)
                        return scan(home, needles)

                    with mock.patch.object(
                        erase_bundle, "residue_scan", found
                    ):
                        left = self.erase(bundle, *selector)
                    self.assertEqual(left, ["stray"])

    def test_a_copy_line_that_stays_in_a_bundle_is_residue(self) -> None:
        self.load(twin(TEXT))
        with (
            mock.patch.object(erase_bundle_plan, "collect_copies", no_copies),
            mock.patch.object(erase_bundle_plan, "plan_changes", no_copies),
        ):
            left = self.erase(self.bundle("b"), *SELECTORS[2])
        self.assertEqual(left, ["raw_line:1"])
