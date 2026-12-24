"""Run one headless learning run at a time on the serve main thread."""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from muninn import (
    review_prompt,
    review_provider_claude,
    review_provider_codex,
    store,
)
from muninn.decision_requests import continue_decisions
from muninn.review_activation import digest
from muninn.review_call import run_call
from muninn.review_catchup import CatchUp, begin, catch_up_due
from muninn.review_claims import UNKNOWN_CONFIG
from muninn.review_codes import CODES
from muninn.review_commit import CommitContext, commit_review
from muninn.review_commit_state import EVIDENCE_ERRORS
from muninn.review_db import database, is_contention
from muninn.review_items import OwnerMessage, admit_owners, judge
from muninn.review_json import canonical_json, canonical_json_value
from muninn.review_models import RequestView
from muninn.review_read_budget import EvidenceLimitError
from muninn.review_request_views import request_row, request_view
from muninn.review_requests import (
    claim_or_refuse_attempt,
    fail_attempt,
    recover_attempts,
)
from muninn.review_settings import POLICY, Settings, load

_PROVIDERS = {
    "claude": review_provider_claude,
    "codex": review_provider_codex,
}
# A Codex run streams the output of its read commands before the answer.
_MAX_STDOUT = 64 * 1024 * 1024
# After a read kept a write out, leave the store to its readers this long.
_READER_TURN_S = 5.0
_FAILURES = {
    "cli_missing": "unavailable",
    "cli_failed": "unavailable",
    "timeout": "deadline",
}


@dataclass
class _Job:
    """Hold one claimed request until the learner writes its outcome."""

    view: RequestView
    attempt_id: str
    session: str
    owners: dict[str, OwnerMessage] = field(
        default_factory=dict[str, OwnerMessage]
    )
    answer: review_prompt.Answer = field(
        default_factory=lambda: review_prompt.Answer(items=[])
    )
    code: str | None = None
    ended: float = 0.0


def _code(error: ValueError | OSError) -> str:
    """Keep known failure causes without exposing exception text."""
    if isinstance(error, OSError):
        return "unavailable"
    cause = error.code if isinstance(error, EvidenceLimitError) else str(error)
    if cause not in CODES:
        cause = EVIDENCE_ERRORS.get(cause, "config")
    return cause


def _fail(conn: sqlite3.Connection, job: _Job, code: str) -> None:
    """Record a failure unless the store already fenced the attempt."""
    try:
        fail_attempt(conn, job.attempt_id, code, job.ended)
    except ValueError as exc:
        if str(exc) != "rejected_fenced":
            raise


def _end_call(conn: sqlite3.Connection, job: _Job) -> None:
    """Record when the run of this attempt ended, and how."""
    conn.execute(
        "UPDATE review_call SET state='completed',ended_at=?,outcome=? "
        "WHERE attempt_id=?",
        (job.ended, job.code or "completed", job.attempt_id),
    )


class Learner:
    """Take one request at a time and keep its outcome until a save."""

    def __init__(
        self, home: Path, stopping: Callable[[], bool] = lambda: False
    ) -> None:
        """Remember the data directory. It recovers no attempt yet.

        Args:
            home: Data directory.
            stopping: Asked during a run. True ends the run.
        """
        self.home = home
        self.stopping = stopping
        self._recovered = False
        self._catchup: CatchUp | None = None
        self._job: _Job | None = None
        self._resume_at = 0.0

    def tick(self, now: float) -> None:
        """Save a waiting outcome, or run at most one ready request.

        Args:
            now: Time in seconds since the epoch used to choose ready work.

        Raises:
            sqlite3.OperationalError: For a database error that is not
                contention.
        """
        if time.monotonic() < self._resume_at:
            return
        try:
            if self._job is not None:
                self._write(self._job)
                return
            try:
                settings = load(self.home)
            except ValueError:
                return
            if settings.enabled:
                self._tick(settings, now)
        except (store.BusyError, store.StoreUnavailableError):
            return
        except sqlite3.OperationalError as exc:
            if not is_contention(exc):
                raise
            self._resume_at = time.monotonic() + _READER_TURN_S

    def _tick(self, settings: Settings, now: float) -> None:
        """Recover once, continue decisions, then run one request."""
        if not self._recovered:
            with database(self.home) as conn:
                recover_attempts(conn, time.time())
            self._recovered = True
        self._catchup = self._catchup or begin(self.home, now)
        catch_up_due(self.home, POLICY, now, self._catchup)
        continue_decisions(self.home, time.time())
        try:
            job = self._claim(now)
            if job is None:
                return
            if job.owners and not self._run(settings, job):
                # Stopped: the next start recovers the attempt.
                self._recovered = False
                return
        except BaseException:
            # No attempt may stay running and block the queue.
            self._recovered = False
            raise
        job.ended = job.ended or time.time()
        self._job = job
        self._write(job)

    def _claim(self, now: float) -> _Job | None:
        """Claim the oldest ready request, new work before history.

        All writes are one transaction, so a busy store can never leave a
        claimed attempt behind.

        Args:
            now: Time used to choose ready work.

        Returns:
            The job, or None when nothing is ready or the claim failed.

        Raises:
            ValueError: If the claim fails for an unexpected cause.
        """
        with database(self.home, transaction=False) as conn:
            row = conn.execute(
                "SELECT id FROM review_request WHERE candidate_id IS NULL "
                "AND state IN ('pending','waiting') "
                "AND (retry_at IS NULL OR retry_at<=?) "
                "ORDER BY CASE WHEN trigger='history' "
                "THEN 1 ELSE 0 END,created_at,from_line,id LIMIT 1",
                (now,),
            ).fetchone()
            if row is None:
                return None
            at = time.time()
            conn.execute("BEGIN IMMEDIATE")
            try:
                attempt = claim_or_refuse_attempt(conn, row["id"], at, now)
            except ValueError as exc:
                if str(exc) != "review_concurrency":
                    raise
                conn.rollback()
                return None
            if isinstance(attempt, RequestView):
                conn.commit()
                return None
            claimed = request_row(conn, row["id"])
            view = request_view(claimed)
            job = _Job(view, attempt.id, claimed["session_root"])
            conn.execute("SAVEPOINT owners")
            try:
                job.owners = admit_owners(conn, self.home, view)
            except (ValueError, OSError) as exc:
                conn.execute("ROLLBACK TO owners")
                job.ended = time.time()
                _fail(conn, job, _code(exc))
                conn.commit()
                return None
            if job.owners:
                conn.execute(
                    "INSERT INTO review_call(attempt_id,round_index,"
                    "budget_account_id,policy_digest,state,reserved_at,"
                    "requested_json,observed_json) "
                    "VALUES(?,1,'learner',?,'reserved',?,'{}',?)",
                    (
                        attempt.id,
                        digest(POLICY),
                        time.time(),
                        canonical_json(UNKNOWN_CONFIG),
                    ),
                )
            conn.commit()
        return job

    def _run(self, settings: Settings, job: _Job) -> bool:
        """Run the provider CLI once in a new empty folder.

        Args:
            settings: Learner settings.
            job: Claimed job. It gets the answer or a failure code.

        Returns:
            False when a stop request ended the run.
        """
        try:
            outcome = self._answer(settings, job)
        except ValueError as exc:
            outcome = str(exc)
        except OSError:
            outcome = "cli_failed"
        job.ended = time.time()
        if outcome == "stopped":
            return False
        if outcome is not None:
            job.code = _FAILURES.get(outcome, "rejected_validation")
        return True

    def _answer(self, settings: Settings, job: _Job) -> str | None:
        """Fill the job's answer, or name why the run gave none.

        Args:
            settings: Learner settings.
            job: Claimed job. It gets the answer.

        Returns:
            None after an answer, else the code of a run with none.

        Raises:
            ValueError: With the code of an unusable result.
        """
        provider = _PROVIDERS[settings.provider]
        executable = provider.find_executable()
        if executable is None:
            return "cli_missing"
        schema = canonical_json_value(review_prompt.Answer.model_json_schema())
        with tempfile.TemporaryDirectory(prefix="muninn-learn-") as temp:
            base = Path(temp)
            work = base / "work"
            work.mkdir()
            (base / "schema.json").write_text(schema)
            env = dict(os.environ)
            # The read commands of the run must read this learner's store.
            env["MUNINN_HOME"] = str(self.home.resolve())
            env["MUNINN_PYTHON"] = sys.executable
            # Marks the log lines of the run's own muninn commands.
            env["MUNINN_LEARNING_RUN"] = "1"
            out = run_call(
                provider.argv(settings, schema, executable, work),
                review_prompt.build(job.session, [*job.owners]),
                work,
                env,
                POLICY.deadline_seconds,
                _MAX_STDOUT,
                self.stopping,
            )
        if out.error_code is not None:
            return out.error_code
        body = provider.decode(out.stdout, POLICY.max_output_bytes)
        job.answer = review_prompt.Answer.model_validate_json(
            body, strict=True
        )
        return None

    def _write(self, job: _Job) -> None:
        """Save the outcome. A busy lock keeps it for a later tick."""
        with database(self.home, transaction=False) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                _end_call(conn, job)
                if job.code is None:
                    self._commit(conn, job)
                else:
                    _fail(conn, job, job.code)
                    conn.commit()
            except ValueError as exc:
                conn.rollback()
                job.code = _code(exc)
                conn.execute("BEGIN IMMEDIATE")
                _end_call(conn, job)
                _fail(conn, job, job.code)
                conn.commit()
        self._job = None

    def _commit(self, conn: sqlite3.Connection, job: _Job) -> None:
        """Judge the items and apply them in one checked commit."""
        row = request_row(conn, job.view.id)
        if (
            row["state"] != "running"
            or row["current_attempt_id"] != job.attempt_id
        ):
            raise ValueError("rejected_fenced")
        result = judge(
            conn, self.home, job.view, job.owners, job.answer, POLICY
        )
        evidence = tuple(
            r[0]
            for r in conn.execute(
                "SELECT evidence_id FROM review_input WHERE request_id=?",
                (job.view.id,),
            )
        )
        conn.commit()
        commit_review(
            conn,
            CommitContext(
                home=self.home,
                request_id=job.view.id,
                attempt_id=job.attempt_id,
                generation=1,
                evidence_ids=evidence,
                now=time.time(),
            ),
            result,
        )
