"""Checked knowledge writes keep the text that the owner gave."""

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

WORD = "StorageTextSynthetic0123456789"


class KnowledgeStorageTextTests(CliLearningCase):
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
        self.records[1] = user_msg(1, f"Use key {WORD} for the cache.")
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

    def save(self, result: ReviewResult) -> Receipt:
        """Hold the real writer lock around the checked commit transaction."""
        with store.writer_lock(self.home):
            return super().save(result)

    def value(self, sql: str) -> Any:
        """Read one scalar from the disposable store."""
        return self.row(sql)[0]

    def test_no_change_reason_matches_storage_audit_and_retry(self) -> None:
        result = self.result([]).model_copy(
            update={"no_change_reason": f"Already known {WORD}"}
        )
        receipt = self.save(result)
        self.assertEqual(
            (receipt.outcome, receipt.no_change_reason),
            ("no_change", f"Already known {WORD}"),
        )
        self.assertEqual(
            self.value("SELECT no_change_reason FROM review_receipt"),
            receipt.no_change_reason,
        )
        code, detail = self.call("learn", "show", receipt.request_id)
        self.assertEqual(
            (code, detail["receipt"]), (0, receipt.model_dump(mode="json"))
        )
        self.conn.execute("UPDATE review_control SET admission=0")
        self.assertEqual(self.save(self.result([self.note()])), receipt)

    def test_replacement_keeps_history_and_current_fts(self) -> None:
        receipt = self.save(
            self.result([self.note(content=f"Original {WORD}")])
        )
        ident = receipt.applied[0].knowledge_id
        old = self.value("SELECT content_json FROM knowledge_version")
        self.context = self.start(2, 2)
        change = self.note(
            action="replace",
            knowledge_id=ident,
            expected_revision=1,
            content=f"Replacement {WORD}",
            conditions=[f"If {WORD}"],
            reason=f"Revised {WORD}",
        )
        receipt = self.save(self.result([change]))
        self.assertEqual(
            (receipt.applied[0].knowledge_id, receipt.applied[0].revision),
            (ident, 2),
        )
        versions = self.conn.execute(
            "SELECT revision,content_json FROM knowledge_version "
            "ORDER BY revision"
        ).fetchall()
        self.assertEqual(len(versions), 2)
        self.assertEqual(versions[0][:], (1, old))
        self.assertEqual(json.loads(old)["content"], f"Original {WORD}")
        body = json.loads(versions[1]["content_json"])
        self.assertEqual(
            (body["content"], body["reason"]),
            (f"Replacement {WORD}", f"Revised {WORD}"),
        )
        self.assertEqual(
            self.row("SELECT current_revision,state FROM knowledge")[:],
            (2, "active"),
        )
        self.assertEqual(
            self.row("SELECT revision,text FROM knowledge_fts")[:],
            (2, f"Replacement {WORD}\nIf {WORD}"),
        )

    def test_unresolved_keeps_text_and_withholds(self) -> None:
        affected = self.save(self.result([self.note()])).applied[0]
        self.context = self.start(2, 2)
        proposal = {
            "claim": f"Uncertain {WORD}",
            "question": f"Which cache uses {WORD}?",
            "affected": [affected.model_dump()],
            "evidence_refs": [self.evidence[0].id],
        }
        receipt = self.save(self.result([], [proposal]))
        row = self.row("SELECT * FROM unresolved")
        self.assertEqual(json.loads(row["item_json"]), proposal)
        self.assertEqual(
            (row["id"], row["request_id"]),
            (receipt.unresolved_ids[0], receipt.request_id),
        )
        self.assertEqual(
            (receipt.outcome, receipt.no_change_reason),
            ("completed_unresolved", None),
        )
        self.assertEqual(self.value("SELECT state FROM knowledge"), "withheld")
        self.assertEqual(self.value("SELECT count(*) FROM knowledge_fts"), 0)
