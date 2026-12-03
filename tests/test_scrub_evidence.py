"""Evidence of a scrubbed text still passes its check against the transcript.

Synthetic rollouts and a temp MUNINN_HOME only. The scrubbed text is
synthetic.
"""

from __future__ import annotations

import unittest

from muninn import scrub
from tests import test_review_evidence as evidence_tests
from tests.ingest_support import rollout
from tests.test_classify import user_msg

SECRET = "hunter2-" + "x9" * 8
SENTENCE = f"Keep {SECRET} as the zebra key."


class ScrubbedEvidenceTests(unittest.TestCase):
    """A stored excerpt and a fresh read of the original must agree."""

    def setUp(self) -> None:
        self.case = evidence_tests.ReviewEvidenceTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.case.records[1] = user_msg(1, SENTENCE)
        self.case.write(rollout(), self.case.records)
        self.case.run_ingest(full=True)

    def test_scrubbed_excerpt_matches_a_fresh_read(self) -> None:
        case = self.case
        record = case.select(2, "/payload/content/0/text")
        case.persist(record)
        self.assertIn(SECRET, record.excerpt or "")
        scrub.scrub(case.conn, home=case.home, text=SECRET, yes=True)
        (checked,) = case.validate(record)
        self.assertEqual(checked.id, record.id)
        stored = case.conn.execute(
            "SELECT excerpt FROM review_evidence WHERE id = ?", (record.id,)
        ).fetchone()[0]
        self.assertEqual(stored, "Keep [scrubbed] as the zebra key.")


if __name__ == "__main__":
    unittest.main()
