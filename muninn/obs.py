"""muninn observability: the call log, the heartbeat, stats and doctor.

The logging, heartbeat and stats code lives in ``obs_log``, ``obs_status``
and ``obs_stats``; this module re-exports it and owns ``doctor``, whose
health checks read private state and the native service. Tests replace ``run``.
"""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
import subprocess
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from pathlib import Path
from typing import TypedDict

from muninn import ingest, platform_io, store, store_check
from muninn.knowledge_read import read_snapshot
from muninn.obs_alerts import monitor_alerts_check, monitoring_on
from muninn.obs_log import ROTATE_BYTES, actor, log_call, log_poller
from muninn.obs_stats import db_space, human_bytes, reread, review_stats, stats
from muninn.obs_status import (
    DATA_FILES,
    count_field,
    install_sha,
    poller_error,
    read_status,
    recall_mode_check,
    review_health,
    review_protocol,
    write_status,
    writer_secure_delete,
)
from muninn.query.index_age import freshness
from muninn.store_check import private_copy, quick_check
from muninn.store_maint import wastes_space

__all__ = [
    "ROTATE_BYTES",
    "CheckResult",
    "DoctorReport",
    "actor",
    "count_field",
    "db_space",
    "doctor",
    "human_bytes",
    "install_sha",
    "log_call",
    "log_poller",
    "poller_error",
    "read_status",
    "review_checks",
    "review_stats",
    "run",
    "stats",
    "write_status",
]

# A store that keeps everything grows by about 3 GiB in a month of heavy use.
DB_WARN_BYTES = 20 * 1024**3

LABEL = "com.muninn"
METRICS_LABEL = "com.muninn.metrics"
# The installer parks a superseded release under this prefix until it
# deletes it (install/steps_release.py names the same string; the
# installer is not importable from the runtime).
PRUNING = ".pruning-"


class CheckResult(TypedDict):
    """One doctor check as it appears in the JSON output."""

    check: str
    ok: bool | None
    level: str
    detail: str


class DoctorReport(TypedDict):
    """The doctor output: overall verdict and every check."""

    ok: bool | None
    checks: list[CheckResult]


def run(argv: Sequence[object]) -> subprocess.CompletedProcess[bytes]:
    """Run launchctl or ps for doctor.

    Tests replace this function so they never touch the real launchd
    domain.

    Args:
        argv: Command and arguments; each is converted with ``str``.

    Returns:
        The completed process; output is captured, never decoded.
    """
    args = [str(a) for a in argv]
    try:
        # A backstop for a hung tool.
        return subprocess.run(args, capture_output=True, timeout=60)
    except (FileNotFoundError, subprocess.TimeoutExpired) as error:
        code = 127 if isinstance(error, FileNotFoundError) else 124
        return subprocess.CompletedProcess(args, code, b"", b"")


def _result(
    name: str,
    ok: object,
    detail: object = "",
    level: str = "error",
) -> CheckResult:
    """Build a check result; ``ok=None`` means "could not tell"."""
    return {
        "check": name,
        "ok": None if ok is None else bool(ok),
        "level": level,
        "detail": str(detail),
    }


def _names(home: Path) -> list[str]:
    """Sorted names in the data directory; empty if it is absent."""
    return sorted(p.name for p in home.iterdir()) if home.is_dir() else []


def _data_dir_mode(home: Path) -> CheckResult:
    """Check private data-directory permissions."""
    present = home.is_dir()
    detail = oct(home.stat().st_mode & 0o777) if present else "absent"
    return _result(
        "data_dir_mode",
        present and platform_io.is_private(home, directory=True),
        detail,
    )


def _file_modes(home: Path) -> CheckResult:
    """Check owner-only file permissions."""
    loose = [
        n
        for n in _names(home)
        if (home / n).is_file() and not platform_io.is_private(home / n)
    ]
    return _result("file_modes", not loose, ",".join(loose))


def _unexpected_files(home: Path) -> CheckResult:
    """The data directory holds only files muninn writes."""
    stray = [
        n
        for n in _names(home)
        if n not in DATA_FILES
        and n != "muninn.sqlite-journal"
        and not n.startswith((store.UNREADABLE_PREFIX, store.RECOVERY_PREFIX))
        and not n.startswith(store.PRE_UPGRADE_PREFIX)
        and not n.startswith(".status.json.")  # an atomic write in flight
    ]
    return _result("unexpected_files", not stray, ",".join(stray))


def _unowned_journal(home: Path) -> CheckResult:
    """No rollback journal is left behind by a crashed writer."""
    journal = (home / "muninn.sqlite-journal").exists()
    return _result(
        "unowned_journal",
        not (journal and store_check.lock_free(home)),
        "a crashed writer's journal: the next writer rolls it back",
    )


def _journal_mode(conn: sqlite3.Connection) -> CheckResult:
    """The store uses the rollback journal, not WAL."""
    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    return _result("journal_mode", mode == "delete", mode)


def _fts_secure_delete(conn: sqlite3.Connection) -> CheckResult:
    """Both FTS indexes zero deleted content."""
    rows = [
        conn.execute(
            f"SELECT v FROM {t}_config WHERE k = 'secure-delete'"
        ).fetchone()
        for t in ("event_fts", "knowledge_fts")
    ]
    return _result("fts_secure_delete", all(r and r[0] == 1 for r in rows))


def _count(conn: sqlite3.Connection, sql: str) -> int:
    """Run a single-count query."""
    return conn.execute(sql).fetchone()[0]


def _missing_sources(conn: sqlite3.Connection) -> CheckResult:
    """Report transcripts that vanished (informational)."""
    missing = _count(
        conn, "SELECT count(*) FROM source WHERE status = 'missing'"
    )
    return _result("missing_sources", True, missing, level="info")


def _other_threads(conn: sqlite3.Connection) -> CheckResult:
    """Report threads of an unrecognised format (informational)."""
    drift = _count(
        conn, "SELECT count(*) FROM source WHERE thread_class = 'other'"
    )
    return _result("other_threads", True, drift, level="info")


def _reread(conn: sqlite3.Connection) -> CheckResult:
    """Say how far a classifier change's one-time re-read has got."""
    got = reread(conn)
    return _result(
        "reread", True, f"{got['pending']} of {got['of']}", level="info"
    )


def _db_size(conn: sqlite3.Connection) -> CheckResult:
    """The database is below the size warning threshold."""
    space = db_space(conn)
    size = space["page_count"] * space["page_size"]
    return _result(
        "db_size",
        size < DB_WARN_BYTES,
        f"{human_bytes(size)}; threshold {human_bytes(DB_WARN_BYTES)}",
        level="warn",
    )


def _db_free_space(conn: sqlite3.Connection) -> CheckResult:
    """Free pages are not a large share of the file."""
    space = db_space(conn)
    free = space["freelist_count"] * space["page_size"]
    return _result(
        "db_free_space",
        not wastes_space(conn),
        f"{human_bytes(free)} free ({space['free_ratio']:.0%})",
        level="warn",
    )


# Order is the order of the checks in the doctor output.
_STORE_CHECKS: tuple[Callable[[sqlite3.Connection], CheckResult], ...] = (
    _journal_mode,
    _fts_secure_delete,
    _missing_sources,
    _other_threads,
    _reread,
    _db_size,
    _db_free_space,
)


@contextlib.contextmanager
def _read_errors(results: list[CheckResult]) -> Generator[None]:
    """Report an SQLite error as a check, so that the next checks run."""
    try:
        yield
    except sqlite3.Error as exc:
        if store_check.stopped(exc):
            raise
        results.append(_result("store_readable", False, type(exc).__name__))


def _store_checks(home: Path) -> list[CheckResult]:
    """Open the store read-only and run every store check."""
    try:
        conn = store.connect_ro(store.db_path(home))
    except store.StoreUnavailableError as exc:
        return [_result("store_readable", False, str(exc)[:80])]
    results = [_result("store_readable", True)]
    with contextlib.closing(conn):
        # extend() keeps the results that came before an SQLite error.
        with _read_errors(results):
            results.extend(check(conn) for check in _STORE_CHECKS)
        # The long reads use only the copy: they would keep a writer out.
        missing = [("review_health", "warn"), ("quick_check", "error")]
        try:
            with _read_errors(results), private_copy(conn, home) as copy:
                with _read_errors(results):
                    results.extend(review_checks(copy, time.time(), home))
                del missing[0]
                results.append(_result("quick_check", *quick_check(copy)))
        except store_check.NotCheckedError as exc:
            results += [_result(n, None, exc, level) for n, level in missing]
    return results


def _writer_pragmas() -> CheckResult:
    """Writers will delete securely."""
    return _result("writer_secure_delete", writer_secure_delete())


def _heartbeat(home: Path) -> CheckResult:
    """The poller reported recently."""
    fresh = freshness(read_status(home))
    return _result("heartbeat", fresh["poller"] == "ok", fresh["index_age_s"])


def _failed_sources(home: Path) -> CheckResult:
    """Report ordinary failed read attempts, including later recoveries."""
    failed = read_status(home).get("failed") or 0
    return _result("failed_sources", not failed, failed, level="warn")


def _poller_error(home: Path) -> CheckResult:
    """The poller's last pass did not end in an exception."""
    err = poller_error(read_status(home))
    return _result("poller_error", err is None, err or "", level="warn")


def _unreadable_files(home: Path) -> CheckResult:
    """Report failed open attempts, including sources later recovered."""
    n = count_field(read_status(home), "unreadable_files")
    return _result("unreadable_files", not n, n, level="warn")


def _aside_files(home: Path) -> CheckResult:
    """No unreadable or recovery store copy remains after a rebuild."""
    # erase cannot scrub these, so they keep erased text until removed.
    kept = [
        n
        for n in _names(home)
        if n.startswith((store.UNREADABLE_PREFIX, store.RECOVERY_PREFIX))
    ]
    return _result("aside_files", not kept, ",".join(kept), level="warn")


def _upgrade_snapshots(home: Path) -> CheckResult:
    """Report retained pre-upgrade archives without removing recovery data."""
    # Recovery archives can hold transcript text that erase cannot scrub;
    # their removal needs an owner decision about recovery and retention.
    kept = [n for n in _names(home) if n.startswith(store.PRE_UPGRADE_PREFIX)]
    return _result("upgrade_snapshot", not kept, ",".join(kept), level="warn")


def release_leftovers(env: Mapping[str, str]) -> list[str]:
    """List only superseded release IDs in the private library."""
    lib = Path(env.get("HOME") or Path.home()) / ".local/lib/muninn"
    try:
        return sorted(path.name for path in lib.glob(".pruning-*"))
    except OSError:
        return []


def _release_leftovers(env: Mapping[str, str]) -> CheckResult:
    """No superseded release is left waiting for deletion."""
    left = release_leftovers(env)
    return _result("release_leftovers", not left, ",".join(left), level="warn")


def _launchd_job(
    name: str = "launchd_job", label: str = LABEL, level: str = "error"
) -> CheckResult:
    """Check whether launchd's positive PID is visible as a live process.

    Args:
        name: The name of the check.
        label: The launchd label of the service.
        level: The level of the check.

    Returns:
        The check result.
    """
    try:
        job = run(["launchctl", "print", f"gui/{os.getuid()}/{label}"])
    except OSError:
        return _result(name, None, "launchctl_unavailable", level)
    if job.returncode:
        detail = {127: "launchctl_unavailable", 124: "launchctl_timeout"}
        return _result(
            name,
            None if job.returncode == 127 else False,
            detail.get(job.returncode, "launchctl_failed"),
            level,
        )
    found = re.findall(rb"^\s*pid = (\d+)\s*$", job.stdout, re.MULTILINE)
    if len(found) != 1 or int(found[0]) <= 0:
        return _result(name, None, "launchctl_pid_unavailable", level)
    pid = str(int(found[0]))
    try:
        process = run(["ps", "-o", "pid=", "-p", pid])
    except OSError:
        return _result(name, None, "process_inspection_unavailable", level)
    verified = (
        process.returncode == 0 and process.stdout.strip() == pid.encode()
    )
    detail = {
        0: pid if verified else "process_pid_unverified",
        127: "process_inspection_unavailable",
        124: "process_inspection_timeout",
    }
    return _result(
        name,
        True if verified else None,
        detail.get(process.returncode, "process_inspection_failed"),
        level,
    )


def _roots_readable(env: Mapping[str, str]) -> CheckResult:
    """Every provider transcript root that exists can be read."""
    blocked = [
        n
        for n, p in ingest.default_roots(env).items()
        if p.exists() and not os.access(p, os.R_OK | os.X_OK)
    ]
    return _result("roots_readable", not blocked, ",".join(blocked))


def _roots_present(env: Mapping[str, str]) -> CheckResult:
    """Report provider roots that do not exist (informational)."""
    absent = [
        n for n, p in ingest.default_roots(env).items() if not p.exists()
    ]
    return _result("roots_present", True, ",".join(absent), level="info")


# Order is the order of the checks in the doctor output.
_DIRECTORY_CHECKS: tuple[Callable[[Path], CheckResult], ...] = (
    _data_dir_mode,
    _file_modes,
    _unexpected_files,
    _unowned_journal,
)


def doctor(home: Path, env: Mapping[str, str]) -> DoctorReport:
    """Run the health checks.

    Only ``error`` level checks decide ``ok``; ``warn`` and ``info`` never
    do. A missing provider source is information, not an error.

    Args:
        home: Data directory.
        env: Environment, for provider roots and ``HOME``.

    Returns:
        ``ok``, None if only ``quick_check`` has no result, and the checks.
    """
    checks = [check(home) for check in _DIRECTORY_CHECKS] + _store_checks(home)
    checks += [_result(*value) for value in review_protocol(home)]
    checks += [
        _writer_pragmas(),
        _heartbeat(home),
        _failed_sources(home),
        _poller_error(home),
        _unreadable_files(home),
        _aside_files(home),
        _upgrade_snapshots(home),
        _release_leftovers(env),
        _launchd_job(),
        _roots_readable(env),
        _roots_present(env),
        _result(*recall_mode_check(home)),
        _result(*monitor_alerts_check(home)),
    ]
    if monitoring_on(home):
        checks.append(_launchd_job("metrics_job", METRICS_LABEL, "warn"))
    ok = all(c["ok"] is not False for c in checks if c["level"] == "error")
    unended = ("quick_check", None) in [(c["check"], c["ok"]) for c in checks]
    return {"ok": None if ok and unended else ok, "checks": checks}


def review_checks(
    conn: sqlite3.Connection, now: float, home: Path
) -> tuple[CheckResult, ...]:
    """Report durable review health without process or repair side effects.

    Args:
        conn: Current normalized store connection.
        now: Observation time in UTC seconds.
        home: Data directory holding the learning settings.

    Returns:
        Finite counts and codes using the existing doctor result contract.
    """
    with read_snapshot(conn):
        return tuple(
            _result(*value) for value in review_health(conn, now, home)
        )
