"""Merge the store of a different person into this store (ADR 0033).

The merge is one SQLite transaction in the writer lock, so an error changes
nothing. Each imported row keeps the origin of its owner.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, cast

from muninn import store, store_merge_know, store_merge_rows
from muninn.store_bundle import (
    BundleInvalidError,
    bundle_store,
    check_bundle,
    read_manifest,
)
from muninn.store_check import stop_checks
from muninn.store_mark import forget_clean
from muninn.store_merge_scopes import map_scopes
from muninn.store_move import counts as store_counts
from muninn.tombstone_intent import TombstoneRow
from muninn.tombstones import append_tombstones

__all__ = ["BundleIsLocalError", "merge_bundle"]

_STORE_ID = re.compile(r"[0-9a-f]{32}")
_LABEL_LENGTH = 64


class BundleIsLocalError(Exception):
    """The bundle holds the store that is merging it."""


def _identity(manifest: dict[str, Any]) -> tuple[str, str | None]:
    """Return the origin id and the store id of a bundle."""
    found = manifest.get("store_id")
    if isinstance(found, str) and _STORE_ID.fullmatch(found):
        return found[:12], found
    home = manifest.get("home")
    if not isinstance(home, str):
        raise BundleInvalidError
    return hashlib.sha256(home.encode()).hexdigest()[:12], None


def _label(manifest: dict[str, Any], origin: str) -> str:
    """Pick the label of a bundle: the manifest, else its home name."""
    text = manifest.get("label")
    if isinstance(text, str) and text.strip():
        return text.strip()[:_LABEL_LENGTH]
    home = manifest.get("home")
    return (Path(home).name if isinstance(home, str) else "") or origin


def _store_origins(
    conn: sqlite3.Connection,
    params: dict[str, str],
    store_id: str | None,
    label: str,
) -> None:
    """Write the origin rows of the owner and of the origins in its bundle."""
    conn.execute(
        "INSERT OR IGNORE INTO main.origin(id, label, store_id)"
        " SELECT id, label, store_id FROM b.origin WHERE id != 'local'"
        " AND id != :me",
        params,
    )
    conn.execute(
        "INSERT INTO main.origin(id, label, store_id) VALUES (?, ?, ?)"
        " ON CONFLICT(id) DO UPDATE SET label = excluded.label",
        (params["o"], label, store_id),
    )


def _count(conn: sqlite3.Connection, table: str, base: int) -> int:
    """Count the rows of a table that the merge added."""
    sql = f"SELECT count(*) FROM main.{table} WHERE id > ?"
    return int(conn.execute(sql, (base,)).fetchone()[0])


def _merge(
    conn: sqlite3.Connection,
    home: Path,
    manifest: dict[str, Any],
    params: dict[str, str],
) -> dict[str, Any]:
    """Run the merge statements in the open transaction."""
    base = store_merge_rows.base_ids(conn)
    mapped_scopes, new_scopes = map_scopes(conn, manifest)
    store_merge_rows.add_sources(conn, params)
    journal = store_merge_rows.add_tombstones(conn, params, base["tombstone"])
    store_merge_rows.add_events(conn, base["event_row"])
    store_merge_rows.add_raw_lines(conn)
    store_merge_rows.add_scrub_records(conn, params)
    store_merge_rows.scrub_held_lines(conn)
    knowledge = store_merge_know.merge_knowledge(
        conn, params["o"], params["me"]
    )
    removed = store_merge_rows.remove_erased(conn, base["event_row"])
    # The journal comes first: a rebuild can then apply the tombstones.
    append_tombstones(home, cast("list[TombstoneRow]", journal))
    return {
        "added": {
            "sources": _count(conn, "source", base["source"]),
            "events": _count(conn, "event_row", base["event_row"]),
            "raw_lines": _count(conn, "raw_line", base["raw_line"]),
            "knowledge": knowledge,
            "tombstones": len(journal),
            "scrub_records": _count(
                conn, "scrub_record", base["scrub_record"]
            ),
        },
        "removed": {"events": removed},
        "scopes": {"mapped": mapped_scopes, "new": new_scopes},
    }


def merge_bundle(
    home: Path, bundle: Path, label: str | None, wait_s: float
) -> dict[str, Any]:
    """Add the data of a bundle of a different person to the store.

    Args:
        home: Data home.
        bundle: Folder that ``export_bundle`` wrote.
        label: A label for the origin, or None to keep the old label.
        wait_s: How long to wait for the writer lock.

    Returns:
        The merge answer: ``origin``, ``label``, ``files``, ``added``,
        ``removed``, ``scopes`` and ``counts``.

    Raises:
        BundleInvalidError: If the bundle is missing, changed or not a store.
        BundleIsLocalError: If the bundle holds this store.
        store.BusyError: If the writer lock stays busy, or if a store check
            does not stop.
    """
    manifest = read_manifest(bundle)
    check_bundle(bundle, pages=True)
    origin, store_id = _identity(manifest)
    with (
        store.writer_lock(home, wait_s=wait_s),
        bundle_store(bundle, home) as copy,
        closing(store.connect_rw(store.db_path(home))) as conn,
    ):
        own = conn.execute(
            "SELECT store_id FROM origin WHERE id = 'local'"
        ).fetchone()[0][:12]
        if origin == own:
            raise BundleIsLocalError
        # A bundle can bring erasures of rows that an earlier merge added.
        stop_checks(home)
        params = {"o": origin, "me": own}
        conn.execute("ATTACH DATABASE ? AS b", (str(copy),))
        known = conn.execute(
            "SELECT label FROM origin WHERE id = ?", (origin,)
        ).fetchone()
        # A label that the person set stays until a flag replaces it.
        shown = (label or "").strip()[:_LABEL_LENGTH] or (
            known[0] if known else _label(manifest, origin)
        )
        forget_clean(home)
        conn.execute("BEGIN IMMEDIATE")
        try:
            _store_origins(conn, params, store_id, shown)
            out = _merge(conn, home, manifest, params)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        return {
            "origin": origin,
            "label": shown,
            "files": sorted(manifest["files"]),
            **out,
            "counts": store_counts(conn),
        }
