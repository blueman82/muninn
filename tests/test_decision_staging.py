"""Check candidate staging against real originals and later batch defects."""

from __future__ import annotations

from unittest import mock

from muninn import decision_candidates, store
from muninn.decision_models import CandidateInput, QuestionDisposition
from tests.decision_support import DecisionCase


class StagingSafetyTests(DecisionCase):
    """Keep missing owner support separate from other validation checks."""

    def test_missing_owner_cannot_hide_later_target_batch_or_unknown_fault(
        self,
    ) -> None:
        saved = self.save(self.result([self.note()])).applied[0]
        self.context = self.start(3, 3)
        missing_owner = self.note(
            kind="preference", evidence_refs=[self.evidence[1].id]
        )
        replacement = self.note(
            action="replace",
            knowledge_id=saved.knowledge_id,
            expected_revision=1,
            evidence_refs=[self.evidence[1].id],
        )
        for fault, changes, unresolved, code in (
            (
                "unknown",
                [missing_owner, self.note(evidence_refs=["E_" + "f" * 32])],
                [],
                "rejected_evidence",
            ),
            (
                "stale",
                [missing_owner, {**replacement, "expected_revision": 2}],
                [],
                "rejected_revision",
            ),
            (
                "duplicate",
                [missing_owner, replacement, replacement],
                [],
                "rejected_revision",
            ),
            (
                "overlap",
                [missing_owner, replacement],
                [
                    {
                        "claim": "Question",
                        "question": "Which applies?",
                        "affected": [saved.model_dump()],
                        "evidence_refs": [],
                    }
                ],
                "rejected_revision",
            ),
        ):
            with self.subTest(fault=fault):
                before = self.projection()
                with self.assertRaisesRegex(ValueError, "^" + code + "$"):
                    self.stage(self.result(changes, unresolved))
                self.assertEqual(self.projection(), before)

    def test_erased_support_and_non_owner_source_fault_refuse(self) -> None:
        before = self.projection()
        self.conn.execute("BEGIN IMMEDIATE")
        self.conn.execute(
            "UPDATE review_evidence SET state='erased',excerpt=NULL"
        )
        value = CandidateInput(
            request_id=self.context.request_id,
            result=self.result([self.note()]),
            disposition=None,
        )
        with self.assertRaisesRegex(ValueError, "^rejected_evidence$"):
            decision_candidates.stage_candidate(
                self.conn, self.home, value, 14.0
            )
        self.conn.rollback()
        self.assertEqual(self.projection(), before)
        self.conn.execute("BEGIN IMMEDIATE")
        self.conn.execute("UPDATE source SET thread_class='subagent'")
        with self.assertRaisesRegex(ValueError, "^rejected_evidence$"):
            decision_candidates.stage_candidate(
                self.conn, self.home, value, 14.0
            )
        self.conn.rollback()
        self.assertEqual(self.projection(), before)

    def test_original_reads_use_one_budget_and_no_new_connection_or_root(
        self,
    ) -> None:
        with (
            mock.patch.object(
                store, "writer_lock", side_effect=AssertionError
            ),
            mock.patch.object(store, "connect_rw", side_effect=AssertionError),
        ):
            self.assertEqual(self.stage().state, "waiting_verification")

    def test_disposition_binds_historical_question(
        self,
    ) -> None:
        question = {
            "claim": "Unknown",
            "question": "Which condition applies?",
            "affected": [],
            "evidence_refs": [],
        }
        ident = self.save(self.result([], [question])).unresolved_ids[0]
        value = CandidateInput(
            request_id=self.context.request_id,
            result=self.result([self.note()]),
            disposition=QuestionDisposition(
                unresolved_id=ident,
                answer="Use token=synthetic-secret",
                affected=(),
                complete=False,
            ),
        )
        view = self.transaction(
            lambda: decision_candidates.stage_candidate(
                self.conn, self.home, value, 14.0
            )
        )
        assert (
            view.candidate is not None
            and view.candidate.disposition is not None
        )
        self.assertEqual(
            view.candidate.disposition.answer, "Use token=synthetic-secret"
        )
        self.assertEqual(
            self.row("SELECT origin_unresolved_id FROM memory_candidate")[0],
            ident,
        )
        self.assertEqual(self.row("SELECT state FROM unresolved")[0], "open")
        empty = CandidateInput(
            request_id=self.context.request_id,
            result=self.result([], [question]),
            disposition=None,
        )
        with self.assertRaisesRegex(ValueError, "^rejected_validation$"):
            self.transaction(
                lambda: decision_candidates.stage_candidate(
                    self.conn, self.home, empty, 14.0
                )
            )

    def test_corrupt_retained_payload_never_renders_complete_display(
        self,
    ) -> None:
        view = self.stage()
        self.conn.execute("DROP TRIGGER memory_candidate_immutable")
        for payload in ("{}", '{"secret":"raw invalid text"}'):
            self.conn.execute(
                "UPDATE memory_candidate SET payload_json=?", (payload,)
            )
            before = self.projection()
            with self.assertRaisesRegex(ValueError, "^decision_invalid$"):
                decision_candidates.show_candidate(self.conn, view.id, 65536)
            self.assertEqual(self.projection(), before)
