"""Check recorded causes and that no record keeps error text."""

from __future__ import annotations

import unittest
from pathlib import Path

from pydantic import BaseModel, ValidationError, field_validator

from muninn import review_codes, review_learner, review_requests

SECRET_MARKER = "SECRET-MARKER-7f3a"
NEW_CODES = (
    "source_unavailable",
    "review_policy_required",
    "incomplete_window",
)
_LIMITS = (
    "evidence_byte_limit",
    "evidence_limit",
    "evidence_record_limit",
    "evidence_selection_limit",
    "evidence_work_limit",
)
_KEPT = (
    *NEW_CODES,
    "rejected_authority",
    "rejected_evidence",
    "rejected_erased",
    "rejected_fenced",
    "rejected_revision",
    "rejected_scope",
    "rejected_validation",
    "deadline",
    *_LIMITS,
)
_code = review_learner._code
_DOCS = Path(__file__).resolve().parents[1] / "docs" / "REFERENCE.md"


class _Model(BaseModel):
    """Raise a validation error that carries the secret in its text."""

    value: int

    @field_validator("value")
    @classmethod
    def _leak(cls, value: int) -> int:
        """Always reject the value with the secret marker in the text."""
        raise ValueError(SECRET_MARKER)


def validation_error() -> ValidationError:
    """Build a real pydantic error whose text holds the marker."""
    try:
        _Model(value=1)
    except ValidationError as exc:
        return exc
    raise AssertionError("validator did not raise")


class CodeCoverageTests(unittest.TestCase):
    """Every kept code is explained, stored and counted."""

    def test_kept_codes_survive_and_have_explanations(self) -> None:
        for code in _KEPT:
            kept = _code(ValueError(code))
            self.assertEqual(kept, code)
            self.assertIn(kept, review_codes.EXPLANATIONS, code)
            self.assertNotEqual(
                review_codes.explain(kept), review_codes.explain("config")
            )

    def test_new_codes_keep_existing_decisions(self) -> None:
        retry: frozenset[str] = review_requests._RETRYABLE
        for code in NEW_CODES:
            self.assertIn(code, review_codes.CODES, code)
            self.assertNotIn(code, retry, code)

    def test_docs_have_a_row_for_each_new_code(self) -> None:
        text = _DOCS.read_text(encoding="utf-8")
        for code in NEW_CODES:
            self.assertIn(f"| `{code}` |", text, code)


class PrivacyTests(unittest.TestCase):
    """ADR 0004: error text never becomes a stored or shown code."""

    def test_failure_code_ignores_message_text(self) -> None:
        for error, code in (
            (validation_error(), "config"),
            (OSError(SECRET_MARKER), "unavailable"),
            (ValueError(SECRET_MARKER), "config"),
        ):
            self.assertEqual(_code(error), code)

    def test_explain_never_echoes_error_text(self) -> None:
        for error in (validation_error(), OSError(SECRET_MARKER)):
            text = review_codes.explain(str(error))
            self.assertEqual(text, review_codes.explain("config"))
            self.assertNotIn(SECRET_MARKER, text)


if __name__ == "__main__":
    unittest.main()
