"""muninn erase --bundle: erase in the store of an export bundle (ADR 0034).

The erase works on a private copy of the bundle store. It never opens the
live store and takes no writer lock. A good run replaces the store, the
journal and the manifest of the bundle. Any error before that leaves each
bundle file as it was.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from contextlib import closing, suppress
from pathlib import Path
from typing import Any, cast

from muninn import store
from muninn.erase_bundle_count import count_removed
from muninn.erase_bundle_plan import BundleRequest, Plan, make_plan
from muninn.erase_bundle_rows import delete_rows, needle_texts
from muninn.erase_residue import (
    archive_residue,
    needles_of,
    residue_scan,
    still_stored,
)
from muninn.erase_select import NO_STORED_SESSION
from muninn.store_bundle import (
    DB_FILE,
    MANIFEST,
    bundle_store,
    check_bundle,
    read_manifest,
    sha,
)
from muninn.tombstone_names import TOMBSTONE_FILE

__all__ = ["BundleRequest", "run_bundle_erase"]

_COUNTS = {
    "sessions": "SELECT count(*) FROM"
    " (SELECT DISTINCT origin, session_root FROM source)",
    "sources": "SELECT count(*) FROM source",
    "events": "SELECT count(*) FROM event_row",
    "raw_lines": "SELECT count(*) FROM raw_line",
    "knowledge": "SELECT count(*) FROM knowledge",
    "tombstones": "SELECT count(*) FROM tombstone",
}


def _snapshot(conn: sqlite3.Connection) -> dict[str, int]:
    """Count the rows that the answer reports."""
    return {k: conn.execute(sql).fetchone()[0] for k, sql in _COUNTS.items()}


def _journal(
    bundle: Path, manifest: dict[str, Any], plan: Plan
) -> tuple[list[bytes], int]:
    """Return the journal lines that stay, and the number that go."""
    if TOMBSTONE_FILE not in manifest["files"]:
        return [], 0
    lines = (bundle / TOMBSTONE_FILE).read_bytes().splitlines(keepends=True)
    kept: list[bytes] = []
    for raw in lines:
        try:
            row = cast("dict[str, Any]", json.loads(raw))
            ident = (
                row["session_root"]
                if row["level"] == "session"
                else row["thread_id"]
            )
            gone = plan.removed_name(
                row.get("origin", "local"), row["provider"], ident
            )
        except (ValueError, KeyError, TypeError):
            gone = False  # a line that is not a tombstone names no session
        if not gone:
            kept.append(raw)
    return kept, len(lines) - len(kept)


def _kept_remotes(manifest: dict[str, Any], keys: set[str]) -> dict[str, Any]:
    """Keep in the manifest only the remotes of the scopes that stay."""
    raw: object = manifest.get("remotes")
    if not isinstance(raw, dict):
        return manifest
    named = cast("dict[str, object]", raw)
    return manifest | {"remotes": {k: named[k] for k in named if k in keys}}


def _stage(bundle: Path, data: bytes | None = None) -> Path:
    """Make a private file in the bundle folder, with the bytes if given."""
    fd, name = tempfile.mkstemp(dir=bundle, prefix=".erase-")
    with os.fdopen(fd, "wb") as handle:
        if data is not None:
            handle.write(data)
    return Path(name)


def _publish(
    bundle: Path,
    manifest: dict[str, Any],
    db: Path,
    journal: Path | None,
    dropped: bool,
) -> None:
    """Replace the files of the bundle, the manifest last."""
    files = dict(manifest["files"])
    files[DB_FILE] = sha(db)
    if journal is not None:
        files[TOMBSTONE_FILE] = sha(journal)
    elif dropped:
        del files[TOMBSTONE_FILE]
    db.replace(bundle / DB_FILE)
    if journal is not None:
        journal.replace(bundle / TOMBSTONE_FILE)
    elif dropped:
        (bundle / TOMBSTONE_FILE).unlink()
    store.write_json_atomic(bundle / MANIFEST, manifest | {"files": files})


def _residue(bundle: Path, texts: list[str]) -> list[str] | int:
    """Look for the removed texts in each file of the bundle."""
    uri = (bundle / DB_FILE).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        needles = [n for n in needles_of(texts) if not still_stored(conn, n)]
        found = residue_scan(bundle, needles)
        archived = archive_residue(conn, needles)
    if archived:
        found.append(f"raw_line:{archived}")
    return found or 0


def _open(copy: Path) -> sqlite3.Connection:
    """Open the working copy for writing, with secure delete on."""
    conn = sqlite3.connect(copy, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA secure_delete=ON")
    conn.execute("PRAGMA foreign_keys=OFF")
    return conn


def _answer(
    bundle: Path, plan: Plan, before: dict[str, int], after: dict[str, int]
) -> dict[str, Any]:
    """Build the counts of the answer."""
    return {
        "mode": plan.mode,
        "bundle": str(bundle),
        "removed": {k: before[k] - after[k] for k in before},
        "kept_sessions": after["sessions"],
    }


def run_bundle_erase(
    bundle: Path, request: BundleRequest, *, dry_run: bool
) -> dict[str, Any]:
    """Erase in the store of a bundle, or count what it would erase.

    Args:
        bundle: The bundle folder.
        request: The selectors.
        dry_run: Count only; no bundle file changes.

    Returns:
        ``dry_run``, ``mode``, ``bundle``, ``removed``, ``kept_sessions``
        and, after a real erase, ``residue``. Counts and paths only. A
        session erase adds ``session``, and ``note`` for an unknown id.

    Raises:
        BundleInvalidError: If the bundle fails its checks.
        SelectError: If a selector or ``--origin`` is wrong.
        ValueError: If a selector is malformed.
        LookupError: If an event ref matches nothing.
        OSError: If the bundle folder cannot be written.
    """
    bundle = bundle.absolute()
    manifest = read_manifest(bundle)
    check_bundle(bundle)
    staged: list[Path] = []
    counted: dict[str, int] = {}
    texts: list[str] = []
    try:
        if not dry_run:
            staged.append(_stage(bundle))  # fails first, if no write access
        with (
            tempfile.TemporaryDirectory(prefix="muninn-erase-") as work,
            bundle_store(bundle, Path(work)) as copy,
            closing(_open(copy)) as conn,
        ):
            plan = make_plan(conn, request)
            if dry_run:
                counted = count_removed(conn, plan)
                before = after = {}
            else:
                texts = needle_texts(conn, plan)
                before = _snapshot(conn)
                conn.execute("BEGIN IMMEDIATE")
                delete_rows(conn, plan)
                after = _snapshot(conn)
                keys = {r[0] for r in conn.execute("SELECT key FROM scope")}
                manifest = _kept_remotes(manifest, keys)
                conn.execute("COMMIT")
                conn.execute(
                    "INSERT INTO event_fts(event_fts) VALUES('rebuild')"
                )
                conn.execute(
                    "INSERT INTO knowledge_fts(knowledge_fts)"
                    " VALUES('rebuild')"
                )
                conn.execute("VACUUM INTO ?", (str(staged[0]),))
        kept, dropped = _journal(bundle, manifest, plan)
        if dry_run:
            kept_count = counted.pop("kept_sessions")
            out: dict[str, Any] = {
                "mode": plan.mode,
                "bundle": str(bundle),
                "removed": counted,
                "kept_sessions": kept_count,
            }
        else:
            out = _answer(bundle, plan, before, after)
        out["removed"]["journal_lines"] = dropped
        out["dry_run"] = dry_run
        if plan.session is not None:
            out["session"] = plan.session
            if not plan.stored:
                out["note"] = NO_STORED_SESSION
        if dry_run:
            return out
        journal = _stage(bundle, b"".join(kept)) if dropped and kept else None
        if journal is not None:
            staged.append(journal)
        _publish(
            bundle, manifest, staged[0], journal, bool(dropped and not kept)
        )
    finally:
        for path in staged:
            with suppress(OSError):
                path.unlink()
    out["residue"] = _residue(bundle, texts)
    return out
