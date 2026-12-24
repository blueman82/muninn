"""Clear erased text from empty space of the store file, with no user step.

The poller does the VACUUM that ``muninn compact`` does, at a quiet time.
"""

from __future__ import annotations

import contextlib
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path

from muninn import obs_log, store
from muninn.review_db import COMMIT_WAIT_MS
from muninn.store_maint import maintenance_connection, vacuum, wastes_space
from muninn.store_mark import CLEAN_FILE, mark_clean

__all__ = ["Cleaner"]

# A VACUUM stops the reads, so it waits until no chat has changed for this
# long, but not longer than the second time.
QUIET_S = 600.0
PATIENCE_S = 86400.0
# After a VACUUM that could not run, for example with a full disk.
RETRY_S = 600.0
_STEPS = 10_000  # SQLite steps between two looks at a stop request


class Cleaner:
    """Do the VACUUM that an erase or many free pages made necessary."""

    def __init__(self, home: Path, stop: Callable[[], bool]) -> None:
        """Start with no try.

        Args:
            home: Data directory.
            stop: Called often in a VACUUM. True ends it with no change.
        """
        self.home = home
        self.stop = stop
        self.since: float | None = None
        self.next_try = 0.0

    def _due(self) -> bool:
        """Tell if the store file needs a VACUUM."""
        if not (self.home / CLEAN_FILE).exists():
            return True
        with contextlib.closing(
            store.connect_ro(store.db_path(self.home))
        ) as conn:
            return wastes_space(conn)

    def _run(self) -> None:
        """Do the VACUUM with the writer lock held, and record it."""
        with maintenance_connection(
            self.home, wait_s=0, commit_ms=COMMIT_WAIT_MS
        ) as conn:
            conn.set_progress_handler(self.stop, _STEPS)
            vacuum(conn, self.home)
            mark_clean(self.home)

    def tick(self, quiet_s: float) -> None:
        """Clear the store file if that is necessary and the time is good.

        A failure is logged by its class name, and a later call tries again.

        Args:
            quiet_s: Time since the last change of a chat.
        """
        now = time.monotonic()
        if now < self.next_try:
            return
        out: dict[str, object] = {"event": "clean"}
        try:
            if not self._due():
                self.since = None
                self.next_try = now + RETRY_S
                return
            if self.since is None:
                self.since = now
            if quiet_s < QUIET_S and now - self.since < PATIENCE_S:
                return
            self._run()
            self.since = None
            # A record that cannot be written must not repeat the VACUUM.
            if not (self.home / CLEAN_FILE).exists():
                self.next_try = time.monotonic() + PATIENCE_S
        except (
            store.StoreUnavailableError,
            store.BusyError,
            ValueError,
            OSError,
            sqlite3.Error,
        ) as exc:
            out = {"event": "clean_failed", "exc": type(exc).__name__}
            self.next_try = time.monotonic() + RETRY_S
        out["duration_s"] = round(time.monotonic() - now, 3)
        obs_log.log_poller(self.home, out)
