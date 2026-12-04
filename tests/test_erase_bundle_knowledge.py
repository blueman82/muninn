"""Knowledge in a bundle stays only with evidence in kept data.

A disposable store with real admitted support, temp homes only.
"""

from __future__ import annotations

import json
import sqlite3
import unittest
from contextlib import closing
from typing import Any

from muninn.store_bundle import read_manifest
from tests.ingest_support import TID, primary, rollout
from tests.store_merge_support import fix_manifest
from tests.test_cli_learning import CliLearningCase

OTHER = "0199abab-0000-4000-8000-000000000001"
CANDIDATE = "C-gone"
DECISION_WORD = "quillbramblefen"
LOCATOR_WORD = "tarnwhistlemoor"
CALL_WORD = "cobaltfernridge"
KNOWLEDGE_TABLES = (
    ("knowledge", "id"),
    ("knowledge_version", "knowledge_id"),
    ("knowledge_claim", "knowledge_id"),
    ("knowledge_support", "knowledge_id"),
    ("knowledge_fts", "knowledge_id"),
)


class BundleKnowledgeTests(CliLearningCase):
    """One knowledge entry cites the session TID. OTHER cites nothing."""

    def setUp(self) -> None:
        super().setUp()
        self.write(rollout(OTHER), primary(OTHER))
        self.run_ingest()
        self.bundle = self.tmp / "bundle"
        code, receipt = self.propose()
        self.assertEqual(code, 0, receipt)
        self.ident = receipt["applied"][0]["knowledge_id"]

    def export(self) -> None:
        """Export the store into the bundle folder."""
        code, out = self.call("export", "--to", str(self.bundle))
        self.assertEqual(code, 0, out)

    def erase(self, *argv: str) -> dict[str, Any]:
        """Erase in the bundle with --yes and require exit 0.

        Args:
            *argv: The selectors.

        Returns:
            The answer.
        """
        code, out = self.call(
            "erase", "--bundle", str(self.bundle), *argv, "--yes"
        )
        self.assertEqual(code, 0, out)
        return out

    def count(self, sql: str, *params: object) -> int:
        """Run one count query on the store of the bundle.

        Args:
            sql: A SELECT that gives one number.
            *params: The values of the query.

        Returns:
            The number.
        """
        uri = (self.bundle / "muninn.sqlite").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            return int(conn.execute(sql, params).fetchone()[0])

    def data(self) -> bytes:
        """Return the bytes of all files of the bundle.

        Returns:
            The bytes of each file, one after the other.
        """
        files = sorted(self.bundle.iterdir())
        return b"".join(path.read_bytes() for path in files)

    def test_knowledge_with_kept_evidence_stays(self) -> None:
        self.export()
        out = self.erase("--keep-session", TID)
        self.assertEqual(out["removed"]["knowledge"], 0)
        sql = "SELECT count(*) FROM knowledge WHERE id = ?"
        self.assertEqual(self.count(sql, self.ident), 1)
        self.assertIn(b"Use Python", self.data())

    def test_knowledge_with_only_removed_evidence_goes(self) -> None:
        self.export()
        self.assertIn(b"Use Python", self.data())
        out = self.erase("--keep-session", OTHER)
        self.assertEqual(out["removed"]["knowledge"], 1)
        for table, column in KNOWLEDGE_TABLES:
            sql = f"SELECT count(*) FROM {table} WHERE {column} = ?"
            self.assertEqual(self.count(sql, self.ident), 0, table)
        self.assertNotIn(b"Use Python", self.data())
        self.assertNotIn(b"requested Python", self.data())

    def test_learning_rows_of_removed_sessions_go(self) -> None:
        request = self.context.request_id
        self.export()
        by_thread = (
            "SELECT count(*) FROM review_request WHERE thread_id = ?",
            "SELECT count(*) FROM review_evidence WHERE thread_id = ?",
        )
        by_request = (
            "SELECT count(*) FROM review_request WHERE id = ?",
            "SELECT count(*) FROM review_attempt WHERE request_id = ?",
            "SELECT count(*) FROM review_receipt WHERE request_id = ?",
            "SELECT count(*) FROM review_input WHERE request_id = ?",
        )
        for sql in by_thread:
            self.assertGreater(self.count(sql, TID), 0, sql)
        for sql in by_request:
            self.assertGreater(self.count(sql, request), 0, sql)
        self.erase("--keep-session", OTHER)
        sql = "SELECT count(*) FROM review_source WHERE thread_id = ?"
        self.assertEqual(self.count(sql, TID), 0)
        for sql in by_thread:
            self.assertEqual(self.count(sql, TID), 0, sql)
        for sql in by_request:
            self.assertEqual(self.count(sql, request), 0, sql)
        self.assertNotIn(request.encode(), self.data())

    def add_rows(self, sql: str, *params: object) -> None:
        """Run one write on the bundle store, then fix the manifest.

        Args:
            sql: An INSERT.
            *params: The values of the query.
        """
        path = self.bundle / "muninn.sqlite"
        with closing(sqlite3.connect(path)) as conn:
            conn.execute(sql, params)
            conn.commit()
        fix_manifest(self.bundle)

    def test_decision_rows_of_removed_sessions_go(self) -> None:
        request = self.context.request_id
        self.export()
        payload = json.dumps({"text": DECISION_WORD})
        self.add_rows(
            "INSERT INTO memory_candidate(id, request_id, payload_json,"
            " digest, normalization_version, enrichment_version, state,"
            " created_at) VALUES (?, ?, ?, ?, 1, 1, ?, 1.0)",
            CANDIDATE,
            request,
            payload,
            "d0",
            "waiting_verification",
        )
        locator = json.dumps({"text": LOCATOR_WORD})
        self.add_rows(
            "INSERT INTO memory_decision(id, candidate_id,"
            " candidate_digest, intent_key, action, locator_json,"
            " submitted_at, state) VALUES (?, ?, ?, ?, ?, ?, 1.0, ?)",
            "D-gone",
            CANDIDATE,
            "d0",
            "intent-gone",
            "approve",
            locator,
            "waiting_verification",
        )
        texts = (
            ("memory_candidate", "payload_json", DECISION_WORD),
            ("memory_decision", "locator_json", LOCATOR_WORD),
        )
        for table, column, word in texts:
            sql = f"SELECT count(*) FROM {table} WHERE {column} LIKE ?"
            self.assertEqual(self.count(sql, f"%{word}%"), 1, table)
            self.assertIn(word.encode(), self.data())
        self.erase("--keep-session", OTHER)
        for table, column, word in texts:
            sql = f"SELECT count(*) FROM {table} WHERE {column} LIKE ?"
            self.assertEqual(self.count(sql, f"%{word}%"), 0, table)
            self.assertNotIn(word.encode(), self.data())
        read_manifest(self.bundle)

    def test_review_calls_of_removed_sessions_go(self) -> None:
        request = self.context.request_id
        self.export()
        sql = "SELECT id FROM review_attempt WHERE request_id = ?"
        uri = (self.bundle / "muninn.sqlite").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            attempt = conn.execute(sql, (request,)).fetchone()[0]
        requested = json.dumps({"text": CALL_WORD})
        self.add_rows(
            "INSERT INTO review_call(attempt_id, round_index,"
            " budget_account_id, policy_digest, state, reserved_at,"
            " requested_json, observed_json)"
            " VALUES (?, 7, ?, ?, ?, 1.0, ?, ?)",
            attempt,
            "acct",
            "p0",
            "completed",
            requested,
            "{}",
        )
        sql = "SELECT count(*) FROM review_call WHERE attempt_id = ?"
        self.assertGreater(self.count(sql, attempt), 0)
        self.assertIn(CALL_WORD.encode(), self.data())
        self.erase("--keep-session", OTHER)
        self.assertEqual(self.count(sql, attempt), 0)
        self.assertNotIn(CALL_WORD.encode(), self.data())
        read_manifest(self.bundle)

    def test_knowledge_with_some_kept_evidence_stays(self) -> None:
        self.assertGreaterEqual(len(self.evidence), 2)
        second = self.evidence[1].id
        self.export()
        path = self.bundle / "muninn.sqlite"
        with closing(sqlite3.connect(path)) as conn:
            revision, claim = conn.execute(
                "SELECT revision, claim_key FROM knowledge_support"
                " WHERE knowledge_id = ?",
                (self.ident,),
            ).fetchone()
            conn.execute(
                "INSERT OR IGNORE INTO knowledge_support VALUES (?, ?, ?, ?)",
                (self.ident, revision, claim, second),
            )
            conn.execute(
                "UPDATE review_evidence SET thread_id = ?, session_root = ?"
                " WHERE id = ?",
                (OTHER, OTHER, second),
            )
            conn.commit()
        fix_manifest(self.bundle)
        out = self.erase("--keep-session", OTHER)
        self.assertEqual(out["removed"]["knowledge"], 0)
        sql = "SELECT count(*) FROM knowledge WHERE id = ?"
        self.assertEqual(self.count(sql, self.ident), 1)
        sql = (
            "SELECT count(*) FROM review_evidence"
            " WHERE thread_id = ? AND excerpt IS NOT NULL"
        )
        self.assertEqual(self.count(sql, TID), 0)


if __name__ == "__main__":
    unittest.main()
