"""Keep recognized secrets out of checked knowledge storage and search."""

from __future__ import annotations

import json
import os
from typing import Any
from unittest import mock

from muninn import review_evidence, store
from muninn.knowledge_models import ReviewResult
from muninn.review_models import Receipt
from tests.ingest_support import rollout
from tests.policy_patch import use_policy
from tests.test_classify import user_msg
from tests.test_cli_learning import CliLearningCase
from tests.test_review_requests import RequestCase

CANARY = "sk-StoragePrivacySynthetic0123456789"
STEP_KEY = "ghp_structural01234567890123456789"


class KnowledgeStoragePrivacyTests(CliLearningCase):
    """Exercise real checked writers using disposable selected originals."""

    def setUp(self) -> None:
        RequestCase.setUp(self)
        patch = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.tmp / "userhome"),
                "MUNINN_HOME": str(self.home),
            },
        )
        patch.start()
        self.addCleanup(patch.stop)
        self.policy = self.policy.model_copy(update={"max_output_bytes": 8192})
        use_policy(self, self.policy)
        self.records[1] = user_msg(1, f"Use key {CANARY} for the cache.")
        self.path = self.write(rollout(), self.records)
        self.run_ingest()
        self.evidence = review_evidence.initial_evidence(
            self.home, self.window(), 4096
        ).excerpts
        for record in self.evidence:
            self.persist(record)
        self.context = self.start()
        self.cwd = self.tmp / "project"
        self.cwd.mkdir()
        self.conn.execute(
            "INSERT INTO scope_path(cwd,scope_id,method) SELECT ?,id,'cwd' "
            "FROM scope WHERE key=?",
            (str(self.cwd), self.scope.project_id),
        )
        original = self.path.read_bytes()
        self.addCleanup(
            lambda: self.assertEqual(self.path.read_bytes(), original)
        )

    def save(self, result: ReviewResult) -> Receipt:
        """Hold the real writer lock around the checked commit transaction."""
        with store.writer_lock(self.home):
            return super().save(result)

    def value(self, sql: str) -> Any:
        """Read one scalar from the disposable store."""
        return self.row(sql)[0]

    def assert_private_storage(self) -> None:
        """Inspect raw durable text and a direct secret-token FTS lookup."""
        for table in (
            "knowledge",
            "knowledge_version",
            "knowledge_claim",
            "knowledge_fts",
            "unresolved",
            "review_receipt",
        ):
            with self.subTest(table=table):
                rows = [
                    tuple(row)
                    for row in self.conn.execute(f"SELECT * FROM {table}")
                ]
                self.assertNotIn(CANARY, json.dumps(rows))
        self.assertEqual(
            self.row(
                "SELECT count(*) FROM knowledge_fts "
                "WHERE knowledge_fts MATCH ?",
                ('"StoragePrivacySynthetic0123456789"',),
            )[0],
            0,
        )

    def test_legitimate_prose_and_null_reason_stay_intact(
        self,
    ) -> None:
        change = self.note(
            content="Authorization: basic configuration",
            conditions=["Only for local caches."],
            reason="The owner requested this.",
        )
        receipt = self.save(self.result([change]))
        body = json.loads(
            self.value("SELECT content_json FROM knowledge_version")
        )
        self.assertEqual(
            body,
            {key: value for key, value in change.items() if key != "action"},
        )
        self.assertIsNone(receipt.no_change_reason)
        self.assertIsNone(
            self.value("SELECT no_change_reason FROM review_receipt")
        )
        self.context = self.start(2, 2)
        self.assertEqual(
            self.save(self.result([])).no_change_reason, "No change."
        )

    def test_original_result_size_is_checked_before_storage(
        self,
    ) -> None:
        result = self.result([self.note(content="sk-" + "X" * 9000)])
        with self.assertRaisesRegex(ValueError, "rejected_validation"):
            self.save(result)
        self.assertEqual(self.counts(), (0, 0, 0, 0, 0, 0, 0))
        self.assertFalse(self.conn.in_transaction)
