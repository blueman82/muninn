"""A replay looks at each related session, and at no other session.

Synthetic source rows and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import random
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest import mock

from muninn import store, tombstone_replay
from muninn.tombstone_intent import IntentRow, TombstoneIntent
from tests.home_support import initialize
from tests.store_support import insert_event, insert_scope, insert_source

type Key = tuple[str, str]
type Parents = dict[Key, str | None]
type Check = tuple[Key, frozenset[str], bool]

SECRET = "f" * 64
# One family with a fork of a fork, a session with no relation, a session
# whose parent is not stored, a loop, and a provider with equal thread ids.
FAMILY: Parents = {
    ("codex", "root"): None,
    ("codex", "child"): "root",
    ("codex", "sibling"): "root",
    ("codex", "grandchild"): "child",
    ("codex", "alone"): None,
    ("codex", "orphan"): "absent",
    ("codex", "loop-a"): "loop-b",
    ("codex", "loop-b"): "loop-a",
    ("claude", "root"): None,
    ("claude", "child"): "root",
}


def ancestors(parents: Parents, key: Key) -> set[str]:
    """Walk the parents of a session until the end, a gap or a loop."""
    found: set[str] = set()
    parent = parents[key]
    while parent and parent not in found and parent != key[1]:
        found.add(parent)
        parent = parents.get((key[0], parent))
    return found


def previous_rule(parents: Parents) -> set[Check]:
    """Name the sessions to check, with a comparison of all pairs."""
    lines = {key: ancestors(parents, key) for key in parents}
    checks: set[Check] = set()
    for (provider, thread), mine in lines.items():
        others = {t: a for (p, t), a in lines.items() if p == provider}
        descendants = {t for t, a in others.items() if thread in a}
        relatives = mine | {t for t, a in others.items() if a & mine}
        for found, older in ((descendants, True), (relatives, False)):
            stored = frozenset((found - {thread}) & set(others))
            if stored:
                checks.add(((provider, thread), stored, older))
    return checks


class RelatedSessionTests(unittest.TestCase):
    """Compare the sessions that a replay checks with the previous rule."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.home.chmod(0o700)
        initialize(self.home)
        self.conn = self.enterContext(
            closing(store.connect_rw(store.db_path(self.home)))
        )
        self.scope = insert_scope(self.conn)

    def fill(self, parents: Parents) -> dict[Key, int]:
        """Replace the stored sessions and return their source ids."""
        self.conn.execute("BEGIN")
        self.conn.execute("DELETE FROM event_row")
        self.conn.execute("DELETE FROM source")
        ids: dict[Key, int] = {}
        for (provider, thread), parent in parents.items():
            ids[provider, thread] = insert_source(self.conn, "new")
            self.conn.execute(
                "UPDATE source SET provider=?, thread_id=?, session_root=?,"
                " path=?, forked_from_id=? WHERE id=?",
                (
                    provider,
                    thread,
                    thread,
                    f"{provider}-{thread}",
                    parent,
                    ids[provider, thread],
                ),
            )
        self.conn.execute("COMMIT")
        return ids

    def checked(self, parents: Parents) -> set[Check]:
        """Plan a replay with one erased line in each session."""
        self.fill(parents)
        rows = tuple(
            IntentRow(provider, "line", None, thread, 9, SECRET, 0.0)
            for provider, thread in parents
        )
        seen: set[Check] = set()

        def record(
            conn: sqlite3.Connection,
            source: sqlite3.Row,
            found: tuple[IntentRow, ...],
            *rest: object,
            **options: Any,
        ) -> None:
            names = frozenset(str(row.thread_id) for row in found)
            self.assertEqual(
                {row.provider for row in found}, {source["provider"]}
            )
            seen.add(
                (
                    (source["provider"], source["thread_id"]),
                    names,
                    bool(options.get("ancestor")),
                )
            )

        with mock.patch.object(tombstone_replay, "_family_lines", record):
            plan = tombstone_replay.plan_transcripts(
                self.conn, TombstoneIntent(rows, ())
            )
        self.assertEqual((plan.sources, plan.events), (set(), set()))
        return seen

    def test_a_family_gives_the_sessions_of_the_previous_rule(self) -> None:
        checks = self.checked(FAMILY)
        self.assertEqual(checks, previous_rule(FAMILY))
        for expected in (
            (
                ("codex", "root"),
                frozenset({"child", "sibling", "grandchild"}),
                True,
            ),
            (
                ("codex", "child"),
                frozenset({"root", "sibling", "grandchild"}),
                False,
            ),
            (("claude", "root"), frozenset({"child"}), True),
        ):
            self.assertIn(expected, checks)
        self.assertFalse([c for c in checks if c[0][1] in ("alone", "orphan")])

    def test_random_families_give_the_same_sessions(self) -> None:
        pick = random.Random(7)
        for _ in range(60):
            names = [str(n) for n in range(pick.randint(1, 8))]
            parents: Parents = {
                (provider, name): pick.choice([None, *names, "absent"])
                for provider in ("codex", "claude")
                for name in names
            }
            with self.subTest(parents=parents):
                self.assertEqual(self.checked(parents), previous_rule(parents))

    def outcome(self, erased: str, holder: str) -> str:
        """Erase a line of one session while another session holds a copy."""
        ids = self.fill(FAMILY)
        insert_event(self.conn, ids["codex", holder], self.scope)
        digest = self.conn.execute(
            "SELECT line_sha256 FROM event_row"
        ).fetchone()[0]
        row = IntentRow("codex", "line", None, erased, 99, digest, 0.0)
        try:
            plan = tombstone_replay.plan_transcripts(
                self.conn, TombstoneIntent((row,), ())
            )
        except ValueError as exc:
            return str(exc)
        return f"removes {len(plan.sources)} and {len(plan.events)}"

    def test_a_copy_in_a_descendant_or_ancestor_stops_the_replay(self) -> None:
        refused = "erasure_history_unverified"
        for erased, holder, expected in (
            ("child", "root", refused),
            ("grandchild", "root", refused),
            ("absent", "orphan", refused),
            ("root", "alone", "removes 0 and 0"),
            ("alone", "root", "removes 0 and 0"),
        ):
            with self.subTest(erased=erased, holder=holder):
                self.assertEqual(self.outcome(erased, holder), expected)

    def test_a_child_of_an_erased_session(self) -> None:
        ids = self.fill(FAMILY)
        names = ("root", "child", "sibling", "grandchild")
        rows = tuple(
            IntentRow("codex", "session", name, None, None, None, 0.0)
            for name in names
        )
        plan = tombstone_replay.plan_transcripts(
            self.conn, TombstoneIntent(rows, ())
        )
        self.assertEqual(plan.sources, {ids["codex", n] for n in names})
        for missing in range(1, len(rows)):
            with (
                self.subTest(missing=names[missing]),
                self.assertRaisesRegex(ValueError, "history_unverified"),
            ):
                tombstone_replay.plan_transcripts(
                    self.conn,
                    TombstoneIntent(
                        rows[:missing] + rows[missing + 1 :],
                        (),
                    ),
                )
