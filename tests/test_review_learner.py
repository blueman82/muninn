"""Check the learner with a fake claude program and a real store."""

from __future__ import annotations

import json
import sys
from unittest import mock

from muninn import (
    review_provider_claude,
    review_requests,
    review_settings,
)
from muninn.review_learner import Learner
from tests.test_review_requests import RequestCase


class LearnerCase(RequestCase):
    """Run Learner ticks against a fake claude with a fixed answer."""

    def setUp(self) -> None:
        super().setUp()
        self.settings = review_settings.Settings(enabled=True)
        review_settings.save(self.home, self.settings)
        self.request = self.enqueue()
        self.exe = self.home / "fake-claude"
        self.fake()
        patch = mock.patch.object(
            review_provider_claude, "find_executable", self.find
        )
        patch.start()
        self.addCleanup(patch.stop)
        self.learner = Learner(self.home)

    def find(self) -> str | None:
        """Stand in for the executable lookup."""
        return str(self.exe) if self.exe.exists() else None

    def fake(self, *items: dict[str, object], raw: str = "") -> None:
        """Write a program that answers these items, or this raw text."""
        envelope = {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "structured_output": {"items": list(items)},
        }
        self.exe.write_text(
            f"#!{sys.executable}\n"
            "import sys\n"
            "sys.stdin.read()\n"
            f"sys.stdout.write({raw or json.dumps(envelope)!r})\n"
        )
        self.exe.chmod(0o755)

    def attempt(self) -> tuple[str | None, str | None]:
        """Return the latest attempt's error code and its request state."""
        return (
            self.conn.execute(
                "SELECT error_code FROM review_attempt"
            ).fetchone()[0],
            self.conn.execute("SELECT state FROM review_request").fetchone()[
                0
            ],
        )

    def count(self, table: str) -> int:
        """Count the rows of one table."""
        return int(
            self.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        )


class LearnerTests(LearnerCase):
    """One tick takes one request through its run."""

    def test_model_change_still_claims_pending_request(self) -> None:
        review_settings.save(
            self.home, self.settings.model_copy(update={"model": "opus"})
        )
        self.learner.tick(13.0)
        self.assertEqual(self.attempt(), (None, "completed"))

    def test_disabled_settings_make_no_call(self) -> None:
        review_settings.save(
            self.home, self.settings.model_copy(update={"enabled": False})
        )
        self.learner.tick(13.0)
        self.assertEqual(self.count("review_attempt"), 0)
        self.assertEqual(self.count("review_call"), 0)

    def test_output_that_is_not_json_is_rejected(self) -> None:
        self.fake(raw="not json")
        self.learner.tick(13.0)
        self.assertEqual(self.attempt()[0], "rejected_validation")

    def test_running_attempt_of_a_stopped_process_is_interrupted(self) -> None:
        attempt = self.transaction(
            lambda: review_requests.claim_attempt(
                self.conn, self.request.id, 12.0
            )
        )
        self.exe.unlink()
        self.learner.tick(13.0)
        row = self.conn.execute(
            "SELECT outcome FROM review_attempt WHERE id=?", (attempt.id,)
        ).fetchone()
        self.assertEqual(row[0], "abandoned")
