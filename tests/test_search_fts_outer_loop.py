"""The candidate search starts its join at the FTS match."""

from __future__ import annotations

import unittest

from muninn.obs_stats import review_records
from muninn.query import search
from muninn.query.ranked import SearchArgs
from tests.store_support import (
    StoreCase,
    insert_event,
    insert_scope,
    insert_source,
)

CWD = "/nonexistent-muninn-fixture/alpha"


class FtsOuterLoopTest(StoreCase):
    """A scope and a time filter keep the FTS table as the first loop.

    The planner can start from the event index of scope and time. Then it
    runs the MATCH once for each event row, which is slow on a large store.
    """

    def setUp(self) -> None:
        super().setUp()
        conn = self.rw()
        conn.execute("BEGIN")
        inside = insert_scope(conn, CWD)
        other = insert_scope(conn, "/nonexistent-muninn-fixture/other")
        src = insert_source(conn)
        # The same session id in the data of a different person.
        conn.execute("INSERT INTO origin VALUES ('0f0f0f0f0f0f', 'them', 'x')")
        theirs = insert_source(conn, "t2")
        conn.execute(
            "UPDATE source SET session_root = 't1', origin = '0f0f0f0f0f0f'"
            " WHERE id = ?",
            (theirs,),
        )
        insert_event(conn, theirs, other, line=1, text="term1 theirs")
        insert_event(
            conn, insert_source(conn, "t3"), other, line=1, text="term1 far"
        )
        for line in range(1, 201):
            scope = inside if line % 50 == 0 else other
            insert_event(
                conn, src, scope, line=line, text=f"term{line % 24} word"
            )
        conn.commit()

    def match_plans(self, args: SearchArgs) -> list[list[str]]:
        """Return the plan of each FTS join that ``search`` runs.

        Args:
            args: The search arguments.

        Returns:
            The steps of the hits, the counts and the tool output hits.
        """
        conn = self.ro()
        seen: list[str] = []
        conn.set_trace_callback(seen.append)
        search(conn, " ".join(f"term{i}" for i in range(16)), **args)
        conn.set_trace_callback(None)
        return [
            [str(r[3]) for r in conn.execute("EXPLAIN QUERY PLAN " + sql)]
            for sql in seen
            if "CROSS JOIN event_row" in sql
        ]

    def test_filters_start_at_the_fts_table_and_match_once(self) -> None:
        # "0:=M1" is one MATCH for each event of the session.
        base: SearchArgs = {"cwd": CWD, "env": {}}
        cases: list[SearchArgs] = [
            {**base, "since": "2026-01-01"},
            {**base, "session": "t1"},
            {**base, "session": "t1", "all_projects": True},
        ]
        for args in cases:
            with self.subTest(args=args):
                plans = self.match_plans(args)
                self.assertEqual(len(plans), 3)
                for plan in plans:
                    self.assertIn(
                        "SCAN event_fts VIRTUAL TABLE INDEX 0:M1", plan[0]
                    )

    def test_no_text_is_read_to_rank_or_count(self) -> None:
        conn = self.ro()
        seen: list[str] = []
        conn.set_trace_callback(seen.append)
        review_records(conn)
        conn.set_trace_callback(None)
        plans = self.match_plans({"cwd": CWD, "env": {}})
        plans += [
            [str(r[3]) for r in conn.execute("EXPLAIN QUERY PLAN " + sql)]
            for sql in seen
        ]
        self.assertEqual(len(plans), 5)
        # The view ``event`` joins the texts under the name t.
        for step in (step for plan in plans for step in plan):
            self.assertNotRegex(step, r"^(SCAN|SEARCH) t\b")

    def test_session_filter_keeps_origins_and_sessions_apart(self) -> None:
        for session, lines in (("t1", 9), ("t1@0f0f0f0f0f0f", 1), ("t3", 1)):
            with self.subTest(session=session):
                out = search(
                    self.ro(),
                    "term1",
                    cwd=CWD,
                    env={},
                    session=session,
                    all_projects=True,
                )
                self.assertEqual(out["stages"]["matches"], lines)


if __name__ == "__main__":
    unittest.main()
