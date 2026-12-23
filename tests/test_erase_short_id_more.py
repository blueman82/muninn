"""Erase with a short id: keep, event, origin and bundle cases.

Synthetic Codex rollouts and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import shutil

from tests.classify_support import codex_meta, reply, user_msg
from tests.erase_short_id_support import (
    FOUR,
    LABEL,
    NEVER,
    NOWHERE,
    ONE,
    OTHER,
    SHORT,
    THREE,
    TWO,
    ShortIdCase,
)
from tests.ingest_support import rollout
from tests.store_merge_support import MergeCase
from tests.store_move_support import GONE, KEEP, rows
from tests.test_erase_bundle import OTHER as BUNDLE_OTHER
from tests.test_erase_bundle import BundleCase


class KeepPrefixTests(ShortIdCase):
    """``--keep-session`` finds a short id as ``muninn session`` does."""

    def test_short_keep_id_keeps_that_session(self) -> None:
        argv = ("--origin", "local", "--keep-session", SHORT, "--yes")
        code, out = self.erase(*argv)
        self.assertEqual(code, 0, out)
        self.assertEqual(out["keep_sessions"], [ONE])
        self.assertEqual(self.events_of(ONE), 2)
        self.assertEqual(self.events_of(OTHER), 0)

    def test_short_keep_id_of_two_sessions_is_refused(self) -> None:
        self.add_two()
        before = self.counts()
        argv = ("--origin", "local", "--keep-session", SHORT, "--yes")
        code, out = self.erase(*argv)
        self.assertEqual(code, 2, out)
        self.assertEqual(out["error"], "keep_session_ambiguous")
        self.assertEqual(out["matches"], [ONE, TWO])
        self.assert_nothing_gone(before)

    def test_short_keep_id_of_four_sessions_lists_all_four(self) -> None:
        self.add_four()
        before = self.four_counts()
        argv = ("--origin", "local", "--keep-session", SHORT, "--yes")
        code, out = self.erase(*argv)
        self.assertEqual(code, 2, out)
        self.assertEqual(out["error"], "keep_session_ambiguous")
        self.assertEqual(out["matches"], [ONE, TWO, THREE, FOUR])
        self.assert_nothing_gone(before)

    def test_unknown_keep_id_is_refused(self) -> None:
        before = self.counts()
        argv = ("--origin", "local", "--keep-session", NOWHERE, "--yes")
        code, out = self.erase(*argv)
        self.assertEqual(code, 2, out)
        self.assertEqual(out["error"], "keep_session_unknown")
        self.assert_nothing_gone(before)

    def test_too_short_keep_id_is_refused(self) -> None:
        before = self.counts()
        argv = ("--origin", "local", "--keep-session", "a", "--yes")
        code, out = self.erase(*argv)
        self.assertEqual(code, 2, out)
        self.assertEqual(out["error"], "session_id_too_short")
        self.assert_nothing_gone(before)


class EventPrefixTests(ShortIdCase):
    """``--event`` already finds a thread prefix and refuses a bad one."""

    def test_short_thread_erases_one_event(self) -> None:
        code, out = self.erase("--event", "codex:abcdef12:2.1", "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["events"], 1)
        self.assertEqual(self.events_of(ONE), 1)
        self.assertEqual(self.events_of(OTHER), 2)

    def test_thread_prefix_of_two_threads_is_refused(self) -> None:
        self.add_two()
        before = self.counts()
        code, out = self.erase("--event", "codex:abcdef12:2.1", "--yes")
        self.assertEqual(code, 2, out)
        self.assertIn("error", out)
        self.assert_nothing_gone(before)

    def test_unknown_thread_is_refused(self) -> None:
        before = self.counts()
        code, out = self.erase("--event", "codex:ffff0000:2.1", "--yes")
        self.assertEqual(code, 2, out)
        self.assertIn("error", out)
        self.assert_nothing_gone(before)


class SessionCommandTests(ShortIdCase):
    """``muninn session`` keeps its answer for a short id."""

    def test_session_command_finds_the_short_id(self) -> None:
        code, out, _ = self.muninn("session", SHORT)
        self.assertEqual(code, 0, out)
        self.assertEqual(out["session"], ONE)

    def test_session_command_refuses_two_sessions(self) -> None:
        self.add_two()
        _, out, _ = self.muninn("session", SHORT)
        self.assertEqual(out["error"], "ambiguous_session")


class OriginPrefixTests(MergeCase):
    """A short id with ``--origin`` looks only in the data of that origin."""

    def merged_origin(self) -> str:
        """Export A with a label, then merge it on computer B.

        Returns:
            The origin id of A.
        """
        self.ok("export", "--to", str(self.bundle), "--label", LABEL)
        self.colleague()
        return self.merge()["origin"]

    def imported(self, origin: str) -> int:
        """Count the events of one origin.

        Args:
            origin: The origin id.

        Returns:
            The number of events.
        """
        sql = (
            "SELECT count(*) FROM event e JOIN source s"
            f" ON s.id = e.source_id WHERE s.origin = '{origin}'"
        )
        return int(rows(self.home, sql)[0][0])

    def test_short_id_of_two_imported_sessions_is_refused(self) -> None:
        origin = self.merged_origin()
        before = self.imported(origin)
        self.assertGreater(before, 0)
        argv = ("--session", "0199cccc", "--origin", LABEL, "--yes")
        code, out, _ = self.muninn("erase", *argv)
        self.assertEqual(code, 2, out)
        self.assertEqual(out["error"], "ambiguous_session")
        want = sorted(f"{root}@{origin}" for root in (KEEP, GONE))
        self.assertEqual(out["matches"], want)
        self.assertEqual(self.imported(origin), before)

    def test_short_id_with_origin_end_is_refused_too(self) -> None:
        origin = self.merged_origin()
        before = self.imported(origin)
        argv = ("--session", f"0199cccc@{origin}", "--yes")
        code, out, _ = self.muninn("erase", *argv)
        self.assertEqual(code, 2, out)
        self.assertEqual(out["error"], "ambiguous_session")
        self.assertEqual(self.imported(origin), before)


class BundleShortIdTests(BundleCase):
    """In a bundle, the session ids follow the rule of the live store."""

    CCCC = sorted((KEEP, GONE, BUNDLE_OTHER))

    def rebuild(self) -> None:
        """Write a new bundle of computer A in the place of the old one."""
        shutil.rmtree(self.bundle)
        self.export()

    def add_one(self) -> None:
        """Add the session ONE to the live store and to a new bundle."""
        records = [
            codex_meta("user", ONE, cwd=str(self.repo)),
            user_msg(1, "first prompt of one"),
            reply(2, "first reply of one"),
        ]
        self.write(rollout(ONE), records)
        self.ok("ingest")
        self.rebuild()

    def test_short_id_erases_in_the_bundle(self) -> None:
        self.add_one()
        code, out = self.erase_bundle("--session", SHORT, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["mode"], "session")
        self.assertEqual(out["session"], ONE)
        want = {KEEP, GONE, BUNDLE_OTHER}
        self.assertEqual(self.sessions(), want)

    def test_short_id_of_three_sessions_is_refused(self) -> None:
        before = self.hashes()
        code, out = self.erase_bundle("--session", "0199cccc", "--yes")
        self.assertEqual(code, 2, out)
        self.assertEqual(out["error"], "ambiguous_session")
        self.assertEqual(out["matches"], self.CCCC)
        self.assertEqual(self.hashes(), before)

    def test_unknown_id_is_refused_in_the_bundle(self) -> None:
        before = self.hashes()
        code, out = self.erase_bundle("--session", NOWHERE, "--yes")
        self.assertEqual(code, 2, out)
        self.assertEqual(out["error"], "unknown_session")
        self.assertEqual(self.hashes(), before)

    def test_too_short_id_is_refused_in_the_bundle(self) -> None:
        before = self.hashes()
        for flag in ("--session", "--keep-session"):
            code, out = self.erase_bundle(flag, "0", "--yes")
            self.assertEqual(code, 2, (flag, out))
            self.assertEqual(out["error"], "session_id_too_short", flag)
        self.assertEqual(self.hashes(), before)

    def test_unknown_full_id_in_the_bundle_has_the_note(self) -> None:
        want = self.sessions()
        code, out = self.erase_bundle("--session", NEVER, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["mode"], "session")
        self.assertEqual(out["note"], "no_stored_session")
        self.assertEqual(self.sessions(), want)

    def test_short_keep_id_in_the_bundle(self) -> None:
        self.add_one()
        code, out = self.erase_bundle("--keep-session", SHORT, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.sessions(), {ONE})

    def test_short_keep_id_of_three_sessions_is_refused(self) -> None:
        before = self.hashes()
        argv = ("--keep-session", "0199cccc", "--yes")
        code, out = self.erase_bundle(*argv)
        self.assertEqual(code, 2, out)
        self.assertEqual(out["error"], "keep_session_ambiguous")
        self.assertEqual(out["matches"], self.CCCC)
        self.assertEqual(self.hashes(), before)

    def test_full_id_of_a_gone_session_still_runs(self) -> None:
        self.ok("erase", "--session", BUNDLE_OTHER, "--yes")
        self.rebuild()
        self.assertNotIn(BUNDLE_OTHER, self.sessions())
        code, out = self.erase_bundle("--session", BUNDLE_OTHER, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["mode"], "session")
        self.assertEqual(out["session"], BUNDLE_OTHER)
