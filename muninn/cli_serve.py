"""``muninn serve``: the KeepAlive poller that launchd runs.

Each loop is a pass, a heartbeat and a sleep.  A pass is skipped, not
waited for, while another writer holds the lock; a human writer can still
wait for a running pass, up to ``WRITER_WAIT_S``.  While a pass runs it also
stamps ``alive_at`` every few seconds, so a long re-read does not look dead.
"""

from __future__ import annotations

import contextlib
import os
import signal
import sqlite3
import time
import uuid
from argparse import Namespace
from collections.abc import Callable
from pathlib import Path
from types import FrameType
from typing import Any, cast

from muninn import (
    ingest,
    obs,
    poller_stop,
    scope,
    store,
)
from muninn.cli_core import WRITER_WAIT_S, Env, Record, Result
from muninn.cli_maint import heartbeat
from muninn.hook_pending import Notes
from muninn.query.index_age import ALIVE_AT
from muninn.review_db import COMMIT_WAIT_MS, is_contention
from muninn.review_learner import Learner
from muninn.store_clean import Cleaner
from muninn.store_maint import finish_erasure

__all__ = ["serve"]

# While a pass runs, say so at most this often. A pass after a classifier
# change re-reads every transcript and takes minutes; without this the
# poller looks dead to the installer and to doctor for all of that time.
ALIVE_EVERY_S = 5.0
# Before the first alive stamp of a pass: older than any monotonic reading.
_NEVER = float("-inf")
# After this many busy passes in a row, a commit waits 3 times as long, so
# that short reads that overlap cannot keep the index out. This stays below
# the 5 s that a reader waits.
PATIENT_AFTER = 5


class _ServeStopError(BaseException):
    """SIGTERM or SIGHUP: leave serve once no transaction is open.

    A ``BaseException`` so the poller's ``except Exception`` error handler
    cannot swallow a stop request.
    """


class _StoreInUseError(BaseException):
    """A long read kept a commit out: end the pass and free the readers.

    A ``BaseException`` so ingest does not count it as a failed source and
    go on to hold up the readers again for the next one.
    """


class _StopAfterCommit:
    """The poller's connection, able to stop right after a transaction ends.

    Once ``stop`` is set mid-transaction, the next COMMIT or ROLLBACK raises
    ``_ServeStopError``.  Ingest commits each source in its own transaction,
    so the poller never leaves a journal behind.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        requested: Callable[[], bool] | None = None,
    ) -> None:
        """Wrap ``conn``; no stop is pending yet."""
        self._conn = conn
        self.stop = False
        self.requested = requested

    def __getattr__(self, name: str) -> Any:
        """Delegate everything but ``execute`` to the real connection."""
        return getattr(self._conn, name)

    def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
        """Execute ``sql``, then stop if one was requested and it ended."""
        try:
            cursor = self._conn.execute(sql, *args)
        except sqlite3.OperationalError as exc:
            if sql != "COMMIT" or not is_contention(exc):
                raise
            raise _StoreInUseError from exc
        if sql in ("COMMIT", "ROLLBACK") and (
            self.stop or (self.requested is not None and self.requested())
        ):
            raise _ServeStopError
        return cursor


class _Poller:
    """State of one ``serve`` process: counters and the live connection."""

    def __init__(self, home: Path, env: Env, interval: float) -> None:
        """Resolve the provider roots and start the counters at zero."""
        self.home = home
        self.env = env
        self.interval = interval
        self.roots = ingest.default_roots(env)
        self.conn: _StopAfterCommit | None = None
        self.passes = self.skipped = self.quiet = 0
        self.busy_row = 0  # busy passes since the last finished pass
        self.idle_every = 1
        self.alive_at = _NEVER  # monotonic time of the last write
        self.beat_failed = False  # logged already in this pass
        self.stop_requested = False  # a stop signal has arrived
        self.stop_generation = uuid.uuid4().hex
        self.learner = Learner(home, self._during_run)
        self.notes = Notes(home, env, self._alive)
        self.cleaner = Cleaner(home, self._during_run)
        # The erase record that is complete in the store.
        self.erased: tuple[int, ...] | None = None
        # Exception class name to the time of its last log line.
        self.learn_errors: dict[str, float] = {}

    def _on_signal(self, signum: int, frame: FrameType | None) -> None:
        """Remember stopping without touching interrupted resources."""
        self.stop_requested = True

    def prepare(self) -> None:
        """Tighten the log mode, install signal handlers, log the start."""
        self.erased = finish_erasure(self.home, None, WRITER_WAIT_S)
        # launchd opens StandardOutPath before Umask applies, leaving it
        # 0644; the log must be owner-only.
        with contextlib.suppress(FileNotFoundError):  # not run by launchd
            (self.home / "poller.log").chmod(0o600)
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, self._on_signal)
        obs.write_status(
            self.home,
            {
                "pid": os.getpid(),
                "stop_generation": self.stop_generation,
                "writer_install_sha": obs.install_sha(self.env),
            },
        )
        # Hourly "idle" line, so a silent log still shows the poller alive.
        self.idle_every = max(1, round(3600 / self.interval))
        obs.log_poller(
            self.home,
            {
                "event": "start",
                "pid": os.getpid(),
                "interval_s": self.interval,
            },
        )

    def close(self) -> None:
        """Close the store connection."""
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    def _review_tick(self) -> None:
        """Advance learning on main. An error there never stops the poller."""
        if self.stop_requested:
            return
        try:
            self.notes.tick()
            self.learner.tick(time.time())
        except Exception as exc:
            # Class name only, like a pass error. Log each class once an
            # hour. The sleep loop asks again every tenth of a second.
            name = type(exc).__name__
            now = time.monotonic()
            if now - self.learn_errors.get(name, _NEVER) >= 3600:
                self.learn_errors[name] = now
                obs.log_poller(self.home, {"event": "error", "exc": name})

    def _during_run(self) -> bool:
        """Show life during a learning run. True asks the run to end."""
        self._stamp()
        return self._requested()

    def _requested(self) -> bool:
        """Remember a native stop request at a transaction boundary."""
        if poller_stop.requested(self.home, os.getpid(), self.stop_generation):
            self.stop_requested = True
        return self.stop_requested

    def _alive(self) -> None:
        """Record that a pass is making progress, at most every few seconds.

        Called during source work or real unlocked Git preparation. Busy
        acquisitions never earn it; only a terminal pass earns a heartbeat.

        Raises:
            _ServeStopError: If a signal is pending outside a transaction.
        """
        if self._requested() and (
            self.conn is None or not self.conn.in_transaction
        ):
            raise _ServeStopError
        self._stamp()

    def _stamp(self) -> None:
        """Write the alive stamp, at most every few seconds."""
        now = time.monotonic()
        if now - self.alive_at < ALIVE_EVERY_S:
            return
        # Stamped before the write: a failed write is not retried for a few
        # seconds, which is better than retrying on every source.
        self.alive_at = now
        # A heartbeat that cannot be written must not abort the pass, but the
        # poller would then go stale with no word why: log it, once a pass.
        try:
            obs.write_status(
                self.home,
                {
                    ALIVE_AT: time.time(),
                    "pid": os.getpid(),
                    "writer_install_sha": obs.install_sha(self.env),
                },
            )
        except OSError as exc:
            if not self.beat_failed:
                self.beat_failed = True
                obs.log_poller(
                    self.home,
                    {"event": "heartbeat_failed", "exc": type(exc).__name__},
                )

    def _clear_alive(self) -> None:
        """Forget the alive stamp once a pass ends, however it ended.

        Between passes only a finished pass shows the poller is healthy, as
        before; the stamp covers the time inside one.
        """
        self.beat_failed = False
        if self.alive_at == _NEVER:
            return
        self.alive_at = _NEVER
        with contextlib.suppress(OSError):
            obs.write_status(self.home, {ALIVE_AT: None})

    def _ingest(self) -> ingest.PassStats:
        """Run writer passes and unlocked Git preparation without waiting."""
        started, total = time.monotonic(), ingest.PassStats()
        facts: scope.CommitFacts = {}
        while True:
            if self._requested():
                raise _ServeStopError
            try:
                with store.writer_lock(self.home, wait_s=0):
                    raw = store.connect_rw(store.db_path(self.home))
                    patience = 3 if self.busy_row >= PATIENT_AFTER else 1
                    raw.execute(
                        f"PRAGMA busy_timeout={COMMIT_WAIT_MS * patience}"
                    )
                    self.conn = _StopAfterCommit(raw, self._requested)
                    try:
                        stats = ingest.ingest(
                            cast(sqlite3.Connection, self.conn),
                            self.roots,
                            on_source=self._alive,
                            commit_facts=facts,
                        )
                    except _StoreInUseError as exc:
                        raise store.BusyError("a read is active") from exc
                    finally:
                        raw.close()
                        self.conn = None
            except ingest.IngestPreparationRequiredError as pending:
                total.accumulate(pending.stats)
                self._alive()
                scope.prepare_commit(pending.lookup, facts)
                self._alive()
            else:
                if self._requested():
                    raise _ServeStopError
                total.accumulate(stats)
                total.duration_s = time.monotonic() - started
                return total

    def _record_pass(self, stats: ingest.PassStats) -> None:
        """Write the heartbeat and, on news or once an hour, a log line."""
        self.passes += 1
        self.busy_row = 0
        heartbeat(
            self.home,
            stats,
            self.env,
            clears_error=True,
            pid=os.getpid(),
            interval_s=self.interval,
            passes=self.passes,
            busy_skips=self.skipped,
        )
        if self.stop_requested:
            raise _ServeStopError
        news = bool(stats.files_changed or stats.failed)
        self.quiet = 0 if news else self.quiet + 1
        if news or self.quiet % self.idle_every == 0:
            obs.log_poller(
                self.home,
                {
                    "event": "pass" if news else "idle",
                    "passes": self.passes,
                    "busy_skips": self.skipped,
                    "files_changed": stats.files_changed,
                    "events_added": stats.events_added,
                    "failed": stats.failed,
                    "duration_s": round(stats.duration_s, 3),
                    "exc": next(iter(stats.errors), None),
                },
            )

    def step(self) -> None:
        """Run one pass; busy and error outcomes are recorded, not raised."""
        try:
            began = time.time()
            try:
                self._record_pass(self._ingest())
                self.notes.began = began
            finally:
                if not self.stop_requested:
                    self.erased = finish_erasure(self.home, self.erased)
            self.cleaner.tick(self.quiet * self.interval)
        except store.BusyError:
            self.skipped += 1
            self.busy_row += 1
            obs.write_status(self.home, {"busy_skips": self.skipped})
        except Exception as exc:
            # Class name only: an exception message can quote transcript
            # text or paths, and poller.log must stay free of both.
            name = type(exc).__name__
            obs.log_poller(self.home, {"event": "error", "exc": name})
            obs.write_status(
                self.home, {"last_error": name, "last_error_at": time.time()}
            )
        finally:
            self._clear_alive()

    def run(self) -> Result:
        """Loop until a stop signal arrives; exit 0 with no output."""
        try:
            while not self._requested():
                began = time.monotonic()
                self.step()
                self._review_tick()
                if not self.stop_requested:
                    # Sleep the rest of the interval so a slow pass does not
                    # stretch the cadence.
                    remaining = max(
                        0.0, self.interval - (time.monotonic() - began)
                    )
                    deadline = time.monotonic() + remaining
                    while not self._requested() and remaining > 0:
                        time.sleep(min(0.1, remaining))
                        self._review_tick()
                        remaining = deadline - time.monotonic()

        except _ServeStopError:
            pass
        obs.log_poller(self.home, {"event": "stop", "passes": self.passes})
        return 0, None


def _quiet_streams(home: Path) -> None:
    """Point stdout and stderr at /dev/null if they are ``poller.log``.

    A job installed with the old plist has launchd writing both streams to
    ``poller.log``, bypassing the log allowlist and the rotation (launchd
    keeps appending to the renamed file). Only a stream that is that very
    file is replaced, so a terminal or a pipe keeps its traceback.

    Args:
        home: Data directory.
    """
    try:
        log = (home / "poller.log").stat()
        null = os.open(os.devnull, os.O_WRONLY)
    except FileNotFoundError:
        return  # no log file, so launchd is not writing to one
    except OSError as exc:
        # Streams that stay on the log would bypass its allowlist.
        obs.log_poller(
            home, {"event": "quiet_failed", "exc": type(exc).__name__}
        )
        return
    try:
        for fd in (1, 2):
            try:
                seen = os.fstat(fd)
            except OSError:
                continue
            if (seen.st_dev, seen.st_ino) == (log.st_dev, log.st_ino):
                try:
                    os.dup2(null, fd)
                except OSError as exc:
                    obs.log_poller(
                        home,
                        {"event": "quiet_failed", "exc": type(exc).__name__},
                    )
    finally:
        os.close(null)


def serve(a: Namespace, env: Env, home: Path, record: Record) -> Result:
    """Run the poller until SIGTERM or SIGHUP.

    Args:
        a: Parsed arguments; ``interval`` is seconds between passes.
        env: Process environment, for the provider roots.
        home: Data directory.
        record: Call-log entry (unused; serve logs to ``poller.log``).

    Returns:
        Exit 0 and no output once stopped; exit 1 after logging a content-
        free ``crash`` line if anything outside a pass raised, so launchd
        restarts it without a traceback reaching a file.
    """
    _quiet_streams(home)
    poller = _Poller(home, env, a.interval)
    try:
        with contextlib.suppress(_ServeStopError):
            poller.prepare()
        return poller.run()
    except Exception as exc:
        # Class name only, like the pass errors above.  Neither write may
        # raise here: launchd must still see exit 1 and restart the job.
        name = type(exc).__name__
        with contextlib.suppress(Exception):
            obs.log_poller(home, {"event": "crash", "exc": name})
        with contextlib.suppress(Exception):
            obs.write_status(
                home, {"last_error": name, "last_error_at": time.time()}
            )
        return 1, None
    finally:
        poller.close()
