"""A wrong file in the folder of the notes stops nothing and breaks nothing."""

from __future__ import annotations

import json
import os
import shutil
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from functools import partial
from pathlib import Path
from typing import Any, cast
from unittest import mock

from muninn import (
    cli_serve,
    erase,
    hook_pending,
    review_settings,
    store,
)
from muninn.hook_pending import forget
from tests.ingest_support import TID
from tests.notes_support import NotesCase

BAD = f"{0:032x}.json"
LINE = b'{"provider":"codex","event":"session-end","env":{},"payload":'


def as_bytes(value: object) -> bytes:
    """Encode one note as the hook does."""
    return json.dumps(value).encode()


def in_sequence() -> AbstractContextManager[object]:
    """List each folder by name, so the bad file comes first."""
    real = Path.iterdir
    return mock.patch.object(
        Path, "iterdir", lambda path: iter(sorted(real(path)))
    )


class NoteSafetyTests(NotesCase):
    """One wrong file, and good notes before and after it."""

    def setUp(self) -> None:
        super().setUp()
        self.hook()
        (self.good,) = self.files()
        self.note: dict[str, Any] = json.loads(self.good.read_bytes())
        self.bad = self.folder / BAD
        self.outside = self.tmp / "outside"
        self.outside.mkdir()

    def cursor(self, **changes: Any) -> dict[str, Any]:
        """Build the note of a Cursor chat."""
        note = {
            "provider": "cursor",
            "event": "pre-compact",
            "env": {},
            "payload": self.cursor_payload(),
        }
        return note | changes

    def damage(self) -> dict[str, bytes]:
        """Name each content that no later try can use."""
        note, payload = self.note, self.note["payload"]
        cursor = self.cursor()
        far = {"workspace_roots": ["/\ud800"]}
        deep = b'{"a":' * 1300 + b"1" + b"}" * 1300
        values: dict[str, object] = {
            "empty": b"",
            "binary": b"\xff\xfe\0",
            "deep list": b"[" * 8000,
            "deep long list": b"[" * 200_000,
            "deep payload": LINE + deep + b"}",
            "long number": b'{"a":' + b"9" * 6000 + b"}",
            "too long": json.dumps(note).encode() + b" " * 9000,
            "list": [1],
            "null": None,
            "no field": {},
            "provider list": note | {"provider": [1]},
            "provider object": note | {"provider": {"a": 1}},
            "provider null": note | {"provider": None},
            "provider other": note | {"provider": "other"},
            "event list": note | {"event": ["session-end"]},
            "event other": note | {"event": "other"},
            "env list": note | {"env": [1]},
            "payload null": note | {"payload": None},
            "session list": note | {"payload": payload | {"session_id": [1]}},
            "session object": note | {"payload": payload | {"session_id": {}}},
            "session half character": note
            | {"payload": payload | {"session_id": "\ud800"}},
            "path half character": note
            | {"payload": payload | {"transcript_path": "/\ud800"}},
            "cursor half character": cursor
            | {"payload": cursor["payload"] | far},
            "cursor env half character": cursor
            | {"env": {"CURSOR_PROJECT_DIR": "/\ud800"}},
        }
        return {
            name: value if isinstance(value, bytes) else as_bytes(value)
            for name, value in values.items()
        }

    def odd(self) -> dict[str, Callable[[], object]]:
        """Name each file that is not a note, but can have its name."""
        note, payload = self.note, self.note["payload"]
        away = self.outside / "away.json"
        away.write_text(json.dumps(note))

        def text(value: object) -> Callable[[], object]:
            return lambda: self.bad.write_text(json.dumps(value))

        def closed() -> None:
            self.bad.write_text(json.dumps(note))
            self.bad.chmod(0)

        def large() -> None:
            with self.bad.open("wb") as handle:
                handle.truncate(200_000_000)

        zero = {"CURSOR_PROJECT_DIR": "/a\0b", "MUNINN_CURSOR_DB": "/x\0y"}
        return {
            "directory": self.bad.mkdir,
            "link": lambda: self.bad.symlink_to(away),
            "dead link": lambda: self.bad.symlink_to("/absent/x"),
            "no permission": closed,
            "pipe": lambda: os.mkfifo(self.bad),
            "200 MB": large,
            "path out of the root": text(
                note | {"payload": payload | {"transcript_path": "/etc/hosts"}}
            ),
            "long path": text(
                note
                | {"payload": payload | {"transcript_path": "/" + "a" * 5000}}
            ),
            "other session": text(
                note | {"payload": payload | {"session_id": "../../x"}}
            ),
            "cursor zero byte": text(self.cursor(env=zero)),
        }

    def remove_bad(self) -> None:
        """Remove what the last kind of damage left."""
        if self.bad.is_dir() and not self.bad.is_symlink():
            self.bad.rmdir()
        else:
            self.bad.unlink(missing_ok=True)

    def fresh(self) -> list[Path]:
        """Write two good notes with names after the name of the bad one."""
        names = (f"{number}{'f' * 31}.json" for number in (0, 9))
        paths = [self.folder / name for name in names]
        for path in paths:
            path.write_text(json.dumps(self.note))
        return paths

    def replay(self, notes: hook_pending.Notes | None = None) -> None:
        """Do one round in the sequence of the names, the bad file first."""
        notes = notes or hook_pending.Notes(self.home, self.env, lambda: None)
        notes.began = time.time() + 1
        notes._resume_at = 0.0
        with mock.patch.dict(os.environ, self.env, clear=True), in_sequence():
            notes.tick()
        self.assertEqual(notes.began, 0.0)

    def losses(self) -> list[str]:
        """Read the code of each logged loss."""
        rows = self.logs("review_enqueued")
        return [r["error_code"] for r in rows if "recovery_gaps" in r]

    def test_a_damaged_note_does_not_stop_the_others(self) -> None:
        self.good.unlink()
        for number, (name, value) in enumerate(self.damage().items(), 1):
            with self.subTest(name):
                self.bad.write_bytes(value)
                self.fresh()
                self.replay()
                self.assertEqual(self.files(), [])
                self.assertEqual(
                    self.losses(), ["rejected_validation"] * number
                )
        self.assertEqual(self.windows(), [(1, 2), (3, 3)])

    def test_a_note_that_is_too_deep_to_read_is_damaged(self) -> None:
        with mock.patch.object(
            hook_pending.json, "loads", side_effect=RecursionError
        ):
            self.replay()
        self.assertEqual(self.files(), [])
        self.assertEqual(self.losses(), ["rejected_validation"])

    def test_a_file_that_is_no_note_does_not_stop_the_others(self) -> None:
        self.good.unlink()
        for name, make in self.odd().items():
            with self.subTest(name):
                make()
                self.fresh()
                self.replay()
                self.assertLessEqual(set(self.files()), {self.bad})
                self.remove_bad()
        self.assertEqual(len(list(self.outside.iterdir())), 1)
        self.assertEqual(self.windows(), [(1, 2), (3, 3)])

    def test_no_file_changes_the_end_of_an_erase(self) -> None:
        self.good.unlink()
        makers = self.odd() | {
            name: partial(self.bad.write_bytes, value)
            for name, value in self.damage().items()
        }
        for name, make in makers.items():
            with self.subTest(name):
                make()
                good = self.fresh()
                with in_sequence():
                    forget(self.home, [("codex", TID)])
                self.assertFalse(any(path.exists() for path in good))
                self.remove_bad()

    def test_an_erase_with_a_pipe_in_the_folder_has_an_answer(self) -> None:
        os.mkfifo(self.bad)
        found = erase.run_erase(self.home, session=TID, env=self.env)
        self.assertEqual(found["residue"], 0)
        self.assertEqual(self.files(), [self.bad])

    def test_an_error_keeps_the_note_for_a_day(self) -> None:
        self.good.rename(self.bad)
        after = self.fresh()
        notes = hook_pending.Notes(self.home, self.env, lambda: None)
        real = hook_pending._take

        def take(home: Path, path: Path, *args: Any) -> bool:
            if path == self.bad:
                raise MemoryError
            return real(home, path, *args)

        with mock.patch.object(hook_pending, "_take", take):
            self.replay(notes)
            self.replay(notes)
            self.assertEqual(self.files(), [self.bad])
            self.assertFalse(any(path.exists() for path in after))
            self.assertEqual(self.losses(), [])
            log = (self.home / "poller.log").read_text()
            self.assertEqual(log.count("MemoryError"), 1)
            notes._started -= 90_000
            os.utime(self.bad, (1, 1))
            self.replay(notes)
        self.assertEqual((self.files(), self.losses()), ([], ["unavailable"]))

    def test_an_error_of_the_notes_does_not_stop_learning(self) -> None:
        poller = self.poller()
        poller.notes.began = time.time() + 1
        with mock.patch.object(
            hook_pending.review_settings, "load", side_effect=RuntimeError
        ):
            poller._review_tick()
        self.assertEqual(cast("mock.Mock", poller.learner.tick).call_count, 1)

    def test_a_stop_of_the_poller_goes_through(self) -> None:
        def stop() -> None:
            raise cli_serve._ServeStopError

        notes = hook_pending.Notes(self.home, self.env, stop)
        with self.assertRaises(cli_serve._ServeStopError):
            self.replay(notes)
        self.assertEqual(self.files(), [self.good])

    def test_a_linked_folder_is_not_ours(self) -> None:
        shutil.rmtree(self.folder)
        self.outside.chmod(0o755)
        self.folder.symlink_to(self.outside)
        names = ("letter.txt", "data.json", BAD, f".{BAD}.half")
        for name in names:
            path = self.outside / name
            path.write_text(json.dumps(self.note))
            os.utime(path, (1, 1))
        self.hook()
        self.replay()
        forget(self.home, [("codex", TID)])
        review_settings.save(self.home, review_settings.Settings())
        self.replay()
        self.assertEqual(
            {path.name for path in self.outside.iterdir()}, set(names)
        )
        self.assertEqual(self.outside.stat().st_mode & 0o777, 0o755)
        self.assertEqual(self.losses(), ["unavailable"])

    def test_only_files_of_muninn_go_away(self) -> None:
        names = ("letter.txt", "data.json", f"{BAD}.old", ".hidden")
        for name in names:
            path = self.folder / name
            path.write_text(json.dumps(self.note))
            os.utime(path, (1, 1))
        self.replay()
        forget(self.home, [("codex", TID)])
        review_settings.save(self.home, review_settings.Settings())
        self.replay()
        self.assertEqual({path.name for path in self.files()}, set(names))

    def test_no_hook_writes_a_note_that_the_poller_refuses(self) -> None:
        self.good.unlink()
        claude = self.payload() | {"cwd": "/\ud800"}
        cursor = self.cursor_payload() | {"workspace_roots": ["/\ud800"]}
        for number, (event, payload, provider) in enumerate(
            (
                ("session-end", claude, "claude"),
                ("session-end", claude, "codex"),
                ("pre-compact", cursor, "cursor"),
            ),
            1,
        ):
            with self.subTest(provider):
                self.hook(event, payload, provider)
                self.assertEqual(self.files(), [])
                self.assertEqual(
                    self.losses(), ["rejected_validation"] * number
                )

    def test_the_mark_of_an_import_has_room(self) -> None:
        size = len(json.dumps(self.note))
        for limit, count in ((size + 17, 1), (size + 18, 2)):
            with mock.patch.object(hook_pending, "_MAX_BYTES", limit):
                self.hook()
            self.assertEqual(len(self.files()), count)
        for path in self.files():
            note = json.loads(path.read_bytes())
            store.write_json_atomic(path, note | {"imported": True})
            self.assertEqual(path.stat().st_size, size + 18)
        with mock.patch.object(hook_pending, "_MAX_BYTES", size + 18):
            self.replay()
        self.assertEqual((self.files(), self.losses()), ([], ["unavailable"]))
        self.assertEqual(self.windows(), [(1, 2), (3, 3)])

    def test_a_time_in_the_future_does_not_hold_a_note(self) -> None:
        later = time.time() + 9e6
        os.utime(self.good, (later, later))
        notes = hook_pending.Notes(self.home, self.env, lambda: None)
        notes.began = time.time()
        with mock.patch.dict(os.environ, self.env, clear=True):
            notes.tick()
        self.assertEqual(self.files(), [])
        self.assertEqual(self.windows(), [(1, 2), (3, 3)])
