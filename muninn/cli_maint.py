"""Command handlers that write the store: ingest, erase and compact."""

from __future__ import annotations

import contextlib
import dataclasses
import shutil
import sqlite3
import time
from argparse import Namespace
from pathlib import Path
from typing import Any, cast

from muninn import (
    classify,
    cli_core,
    cursor_import,
    erase,
    erase_bundle,
    erase_origin,
    erase_select,
    ingest,
    obs,
    scrub,
    store,
    store_bundle,
    tool_output_switch,
)
from muninn.cli_core import Env, Out, Record, Result, counts
from muninn.obs_start_ratings import start_ratings

# The live rating count reads each start session again. So a pass reuses a
# recent count, and does not read the sessions again after each pass.
RATINGS_MAX_AGE_S = 300.0
DRY_RUN_NOTE = "dry run: add --yes to erase"

__all__ = [
    "compact",
    "erase_command",
    "heartbeat",
    "ingest_command",
    "scrub_command",
    "tool_output_command",
]


def live_ratings(home: Path, now: float) -> dict[str, object]:
    """Return a fresh ``start_ratings`` value for ``status.json``.

    Args:
        home: Data directory.
        now: The time of the pass.

    Returns:
        ``{"start_ratings": value}`` with ``at``, ``by_provider`` and
        ``unresolved_by_provider``. An empty dict when the current value
        is younger than ``RATINGS_MAX_AGE_S``, or the store is missing or
        cannot be read.
    """
    current = obs.read_status(home).get("start_ratings")
    if isinstance(current, dict):
        at = cast("dict[str, object]", current).get("at")
        if isinstance(at, int | float) and now - at < RATINGS_MAX_AGE_S:
            return {}
    path = store.db_path(home)
    if not path.is_file():
        return {}
    try:
        # A read connection needs no writer lock, so a busy pass still
        # gets its count.
        with contextlib.closing(store.connect_ro(path)) as conn:
            found = start_ratings(conn, home)
    except (store.StoreUnavailableError, OSError, sqlite3.Error):
        return {}
    keys = ("by_provider", "unresolved_by_provider")
    return {"start_ratings": {"at": now} | {k: found[k] for k in keys}}


def heartbeat(
    home: Path,
    stats: ingest.PassStats,
    env: Env,
    *,
    clears_error: bool = False,
    **extra: Any,
) -> None:
    """Publish invocation work totals once a terminal ingest pass finishes.

    Only counts and versions go in: the file is read by ``doctor`` and by
    every answer's freshness fields, so it must never hold transcript text.

    Args:
        home: Data directory.
        stats: Committed work and attempt totals, including recovered sources.
        env: Process environment, for the install revision.
        clears_error: Forget ``last_error``; only the poller's own good
            pass says its failure is over.
        **extra: Further fields, such as the poller's pid and pass count.
    """
    fields = dataclasses.asdict(stats)
    # A manual ``ingest`` succeeding says nothing about whether the poller
    # (a different process, perhaps a different release) is working again,
    # so only the poller's pass clears the error it left.
    cleared = {"last_error": None, "last_error_at": None}
    now = time.time()
    obs.write_status(
        home,
        fields
        | (cleared if clears_error else {})
        | {
            "last_pass_at": now,
            "duration_s": round(stats.duration_s, 3),
            "classifier_version": classify.CLASSIFIER_VERSION,
            "schema_version": store.SCHEMA_VERSION,
            "install_sha": obs.install_sha(env),
        }
        | live_ratings(home, now)
        | extra,
    )


def ingest_command(
    a: Namespace, env: Env, home: Path, record: Record
) -> Result:
    """Catch up with transcripts; a full pass also imports Cursor history."""
    cursor_db = (
        cursor_import.default_database(ingest.provider_home(env), env=env)
        if a.full
        else None
    )
    stats = ingest.run_pass(
        home,
        ingest.default_roots(env),
        full=a.full,
        wait_s=cli_core.WRITER_WAIT_S,
    )
    if cursor_db is not None and cursor_db.is_file():
        cursor_import.run(
            home,
            cursor_db,
            cli_core.current_dir(env),
            cli_core.WRITER_WAIT_S,
        )
    heartbeat(home, stats, env)
    out: Out = {"ingest": dataclasses.asdict(stats)}
    record["counts"] = counts(out["ingest"])
    return 0, out


def _selectors(a: Namespace) -> erase_select.Keep:
    """Check the selector rules of ``muninn erase``.

    Args:
        a: The parsed arguments.

    Returns:
        The keep selectors.

    Raises:
        SelectError: ``selector_missing``, ``selector_conflict`` or
            ``keep_needs_bundle_or_origin``. No file has changed then.
    """
    keep = erase_select.Keep(
        tuple(a.keep_scope), tuple(a.keep_session), a.keep_match
    )
    remove = a.session is not None or a.event is not None
    remove = remove or a.match is not None
    if not (remove or keep or a.origin is not None):
        raise erase_select.SelectError("selector_missing")
    if remove and keep:
        raise erase_select.SelectError("selector_conflict")
    if keep and a.bundle is None and a.origin is None:
        raise erase_select.SelectError("keep_needs_bundle_or_origin")
    return keep


def erase_command(
    a: Namespace,
    env: Env,
    home: Path,
    record: Record,
) -> Result:
    """Run ``muninn erase``; without ``--yes`` it is always a dry run."""
    dry = a.dry_run or not a.yes
    try:
        keep = _selectors(a)
        if a.bundle is not None:
            return _erase_bundle(a, keep, dry, record)
        if a.origin is not None and not (
            keep or a.session or a.event or a.match
        ):
            return _erase_origin(a, home, record)
        out: Out = erase.run_erase_request(
            home,
            erase.EraseRequest(
                a.session,
                a.event,
                a.match,
                dry,
                a.origin,
                keep,
                strict_ids=True,
            ),
            env=env,
            wait_s=cli_core.WRITER_WAIT_S,
        )
    except erase_select.SelectError as refused:
        found = {"matches": refused.matches} if refused.matches else {}
        return 2, {"error": str(refused)} | found
    if dry and not a.dry_run:
        out.setdefault("note", DRY_RUN_NOTE)
    record["counts"] = counts(out)
    return 0, out


def _erase_bundle(
    a: Namespace, keep: erase_select.Keep, dry: bool, record: Record
) -> Result:
    """Run ``muninn erase --bundle``; the live store stays shut."""
    request = erase_bundle.BundleRequest(
        a.session, a.event, a.match, a.origin, keep
    )
    try:
        out: Out = erase_bundle.run_bundle_erase(
            Path(a.bundle).expanduser(), request, dry_run=dry
        )
    except store_bundle.BundleInvalidError:
        return 2, {"error": "bundle_invalid"}
    if dry and not a.dry_run:
        out.setdefault("note", DRY_RUN_NOTE)
    record["counts"] = counts(out["removed"])
    return 0, out


def _erase_origin(a: Namespace, home: Path, record: Record) -> Result:
    """Run ``muninn erase --origin``; without ``--yes`` it only reports."""
    out: Out = erase_origin.run_erase_origin(
        home,
        a.origin,
        yes=a.yes and not a.dry_run,
        wait_s=cli_core.WRITER_WAIT_S,
    )
    if out["dry_run"]:
        out["note"] = DRY_RUN_NOTE
    record["counts"] = counts(out)
    return 0, out


def scrub_command(
    a: Namespace, env: Env, home: Path, record: Record
) -> Result:
    """Run ``muninn scrub``; without ``--yes`` it is always a dry run."""
    out: Out = scrub.run_scrub(
        home,
        a.text,
        yes=a.yes,
        wait_s=cli_core.WRITER_WAIT_S,
        env=env,
    )
    if not a.yes:
        out["note"] = "dry run: add --yes to scrub"
    record["counts"] = counts(out)
    return 0, out


def tool_output_command(
    a: Namespace, env: Env, home: Path, record: Record
) -> Result:
    """Run ``muninn tool-output``: turn new tool output copies on or off."""
    if a.state != "status":
        tool_output_switch.set_enabled(home, a.state == "on")
    on = tool_output_switch.enabled(home)
    return 0, {"tool_output": "on" if on else "off"}


def compact(a: Namespace, env: Env, home: Path, record: Record) -> Result:
    """VACUUM the store under the writer lock.

    The poller skips its passes while the lock is held.  VACUUM copies the
    database, so it needs about one database's worth of free disk.

    Args:
        a: Parsed arguments (unused).
        env: Process environment (unused).
        home: Data directory.
        record: Call-log entry; receives the before and after sizes.

    Returns:
        Exit 0 and the sizes plus the new space report.

    Raises:
        StoreUnavailableError: If there is no store yet.
        ValueError: If the disk is too full to hold the copy.
    """
    db = store.db_path(home)
    if not db.exists():
        raise store.StoreUnavailableError("no store")
    with store.writer_lock(home, wait_s=cli_core.WRITER_WAIT_S):
        conn = store.connect_rw(db)
        try:
            before = db.stat().st_size
            free = shutil.disk_usage(home).free
            if free < before:
                raise ValueError(f"need {before} bytes free, have {free}")
            conn.execute("VACUUM")
            space: Any = obs.db_space(conn)
        finally:
            conn.close()
    after = db.stat().st_size
    sizes = {"bytes_before": before, "bytes_after": after}
    record["counts"] = dict(sizes)
    return 0, {"compact": sizes, "db_space": space}
