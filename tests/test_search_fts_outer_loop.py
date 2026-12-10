"""The candidate search starts its join at the FTS match."""

from __future__ import annotations

import unittest

from muninn.query.ranked import SearchArgs, candidate_rows
from tests.store_support import (
    StoreCase,
    insert_event,
    insert_scope,
    insert_source,
)

# A long prompt gives a MATCH with many OR terms, as automatic recall does.
QUERY = " OR ".join(f'"term{i}"' for i in range(24))
CWD = "/nonexistent-muninn-fixture/alpha"


class FtsOuterLoopTest(StoreCase):
    """A scope and a time filter keep the FTS table as the first loop.

    The planner can start from the event index of scope and time. Then it
    runs the MATCH once for each event row, which is slow on a large store.
    """

    def setUp(self) -> None:
        super().setUp()
        conn = self.rw()
        inside = insert_scope(conn, CWD)
        other = insert_scope(conn, "/nonexistent-muninn-fixture/other")
        src = insert_source(conn)
        for line in range(1, 201):
            scope = inside if line % 50 == 0 else other
            insert_event(
                conn, src, scope, line=line, text=f"term{line % 24} word"
            )
        conn.commit()

    def first_step(self, args: SearchArgs) -> str:
        """Return the first step of the plan of the candidate query.

        Args:
            args: The search arguments.

        Returns:
            The detail text of the first row of the query plan.
        """
        conn = self.ro()
        seen: list[str] = []
        conn.set_trace_callback(seen.append)
        candidate_rows(conn, QUERY, args)
        conn.set_trace_callback(None)
        sql = next(s for s in seen if "event_fts MATCH" in s)
        plan = conn.execute("EXPLAIN QUERY PLAN " + sql).fetchall()
        return str(plan[0][3])

    def test_scope_and_since_start_at_the_fts_table(self) -> None:
        args: SearchArgs = {"cwd": CWD, "env": {}, "since": "2026-01-01"}
        self.assertTrue(
            self.first_step(args).startswith("SCAN event_fts"),
            self.first_step(args),
        )


if __name__ == "__main__":
    unittest.main()
