"""Erase with a short or unknown ``--session`` id in the live store.

Synthetic Codex rollouts and a temp MUNINN_HOME only.
"""

from __future__ import annotations

from contextlib import closing
from unittest import mock

from muninn import erase, store
from muninn.tombstone_names import TOMBSTONE_FILE
from tests.erase_short_id_support import (
    FOUR,
    NEVER,
    NOWHERE,
    ONE,
    OTHER,
    SHORT,
    THREE,
    TWO,
    ShortIdCase,
)

NO_STORED = "no_stored_session"


class SessionPrefixTests(ShortIdCase):
    """``--session`` finds a short id as ``muninn session`` does."""

    def test_short_id_erases_the_session(self) -> None:
        self.assertEqual(self.events_of(ONE), 2)
        code, out = self.erase("--session", SHORT, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["events"], 2)
        self.assertEqual(out["session"], ONE)
        self.assertNotIn("note", out)
        self.assertEqual(self.events_of(ONE), 0)
        self.assertEqual(self.events_of(OTHER), 2)

    def test_dry_run_with_short_id_counts_and_keeps(self) -> None:
        code, out = self.erase("--session", SHORT)
        self.assertEqual(code, 0, out)
        self.assertIs(out["dry_run"], True)
        self.assertEqual(out["events"], 2)
        self.assertEqual(out["session"], ONE)
        self.assertIn("note", out)
        self.assertNotEqual(out["note"], NO_STORED)
        self.assertEqual(self.events_of(ONE), 2)

    def test_full_id_answer_shows_the_full_id(self) -> None:
        code, out = self.erase("--session", ONE, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual((out["events"], out["session"]), (2, ONE))
        self.assertEqual(self.events_of(ONE), 0)

    def test_short_id_of_two_sessions_is_refused(self) -> None:
        self.add_two()
        before = self.counts()
        self.assertEqual(before, {ONE: 2, TWO: 2, OTHER: 2})
        code, out = self.erase("--session", SHORT, "--yes")
        self.assertEqual(code, 2, out)
        self.assertEqual(out["error"], "ambiguous_session")
        self.assertEqual(out["matches"], [ONE, TWO])
        self.assert_nothing_gone(before)

    def test_short_id_of_four_sessions_lists_all_four(self) -> None:
        self.add_four()
        before = self.four_counts()
        self.assertEqual(set(before.values()), {2})
        code, out = self.erase("--session", SHORT, "--yes")
        self.assertEqual(code, 2, out)
        self.assertEqual(out["error"], "ambiguous_session")
        self.assertEqual(out["matches"], [ONE, TWO, THREE, FOUR])
        self.assert_nothing_gone(before)

    def test_one_character_prefix_is_too_short(self) -> None:
        before = self.counts()
        code, out = self.erase("--session", "a", "--yes")
        self.assertEqual(code, 2, out)
        self.assertEqual(out["error"], "session_id_too_short")
        self.assert_nothing_gone(before)

    def test_seven_character_prefix_is_too_short(self) -> None:
        before = self.counts()
        code, out = self.erase("--session", SHORT[:7], "--yes")
        self.assertEqual(code, 2, out)
        self.assertEqual(out["error"], "session_id_too_short")
        self.assert_nothing_gone(before)

    def test_too_short_in_dry_run_is_refused(self) -> None:
        code, out = self.erase("--session", "a")
        self.assertEqual(code, 2, out)
        self.assertEqual(out["error"], "session_id_too_short")
        self.assertEqual(self.events_of(ONE), 2)

    def test_longer_prefix_picks_one_of_two(self) -> None:
        self.add_two()
        code, out = self.erase("--session", "abcdef12-9", "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["session"], TWO)
        self.assertEqual(self.counts(), {ONE: 2, TWO: 0, OTHER: 2})

    def test_unknown_short_id_is_refused(self) -> None:
        before = self.counts()
        code, out = self.erase("--session", NOWHERE, "--yes")
        self.assertEqual(code, 2, out)
        self.assertEqual(out["error"], "unknown_session")
        self.assert_nothing_gone(before)

    def test_unknown_full_id_writes_tombstones(self) -> None:
        before = self.counts()
        code, out = self.erase("--session", NEVER, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["note"], NO_STORED)
        self.assertEqual(out["events"], 0)
        self.assertGreater(out["tombstones"], 0)
        self.assertGreater(self.tombstones(), 0)
        self.assertIn(NEVER, (self.home / TOMBSTONE_FILE).read_text())
        self.assertEqual(self.counts(), before)

    def test_unknown_full_id_in_dry_run_has_the_note(self) -> None:
        before = self.counts()
        code, out = self.erase("--session", NEVER)
        self.assertEqual(code, 0, out)
        self.assertIs(out["dry_run"], True)
        self.assertEqual(out["note"], NO_STORED)
        self.assert_nothing_gone(before)

    def test_unknown_id_in_dry_run_is_refused(self) -> None:
        code, out = self.erase("--session", NOWHERE, "--dry-run")
        self.assertEqual(code, 2, out)
        self.assertEqual(out["error"], "unknown_session")


class PythonEraseTests(ShortIdCase):
    """The function ``erase.erase`` uses the lookup of the command."""

    def test_python_erase_finds_the_short_id(self) -> None:
        with closing(store.connect_rw(store.db_path(self.home))) as conn:
            out = erase.erase(
                conn,
                home=self.home,
                session=SHORT,
                dry_run=True,
                env=self.env,
            )
        self.assertEqual(out["session"], ONE)
        self.assertEqual(out["events"], 2)

    def test_python_erase_refuses_a_short_id_of_two(self) -> None:
        self.add_two()
        before = self.counts()
        with (
            closing(store.connect_rw(store.db_path(self.home))) as conn,
            self.assertRaises(ValueError) as caught,
        ):
            erase.erase(conn, home=self.home, session=SHORT, env=self.env)
        self.assertEqual(str(caught.exception), "ambiguous_session")
        self.assert_nothing_gone(before)

    def test_python_erase_keeps_today_for_an_unknown_id(self) -> None:
        before = self.counts()
        with closing(store.connect_rw(store.db_path(self.home))) as conn:
            out = erase.erase(
                conn, home=self.home, session=NOWHERE, env=self.env
            )
        self.assertEqual(out["note"], NO_STORED)
        self.assertEqual(out["events"], 0)
        self.assertGreater(self.tombstones(), 0)
        self.assertIn(NOWHERE, (self.home / TOMBSTONE_FILE).read_text())
        self.assertEqual(self.counts(), before)

    def test_python_erase_keeps_a_too_short_id_literal(self) -> None:
        with closing(store.connect_rw(store.db_path(self.home))) as conn:
            out = erase.erase(
                conn,
                home=self.home,
                session="a",
                dry_run=True,
                env=self.env,
            )
        self.assertEqual(out["note"], NO_STORED)
        self.assertEqual(out["events"], 0)
        self.assertEqual(self.events_of(ONE), 2)
        self.assertEqual(self.tombstones(), 0)

    def test_python_erase_notes_an_unknown_full_id(self) -> None:
        with closing(store.connect_rw(store.db_path(self.home))) as conn:
            out = erase.erase(
                conn,
                home=self.home,
                session=NEVER,
                dry_run=True,
                env=self.env,
            )
        self.assertEqual(out["note"], NO_STORED)
        self.assertEqual(self.tombstones(), 0)

    def test_journal_gets_the_full_id_before_the_events_go(self) -> None:
        stop = mock.patch.object(
            erase, "_commit", side_effect=RuntimeError("stop")
        )
        with (
            closing(store.connect_rw(store.db_path(self.home))) as conn,
            stop,
            self.assertRaises(RuntimeError),
        ):
            erase.erase(conn, home=self.home, session=SHORT, env=self.env)
        journal = (self.home / TOMBSTONE_FILE).read_text()
        self.assertIn(ONE, journal)
        self.assertEqual(self.events_of(ONE), 2)


class GoneSessionTests(ShortIdCase):
    """A full id of an erased session keeps the erase of today."""

    def test_full_id_of_a_gone_session_still_erases(self) -> None:
        code, out = self.erase("--session", ONE, "--yes")
        self.assertEqual(code, 0, out)
        first = self.tombstones()
        self.assertGreater(first, 0)
        code, out = self.erase("--session", ONE, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["events"], 0)
        self.assertGreater(out["tombstones"], 0)
        self.assertEqual(out["session"], ONE)
        self.assertNotIn("note", out)

    def test_short_id_of_a_gone_session_is_refused(self) -> None:
        code, out = self.erase("--session", ONE, "--yes")
        self.assertEqual(code, 0, out)
        first = self.tombstones()
        code, out = self.erase("--session", SHORT, "--yes")
        self.assertEqual(code, 2, out)
        self.assertEqual(out["error"], "unknown_session")
        self.assertEqual(self.tombstones(), first)
        self.assertEqual(self.events_of(OTHER), 2)
