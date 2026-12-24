"""muninn scrub: change one text to ``[scrubbed]`` and keep all other text.

A dry run counts the places that hold the text. A real run changes the
event texts, the archived lines, the knowledge, learning and decision rows.
Muninn never changes a provider transcript or a saved tool output file.
Scrub records make a later read of the same line or file scrub the same
text. The answers and the logs never hold the text.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Mapping
from contextlib import ExitStack, suppress
from pathlib import Path

from muninn import erase, ingest, scrub_rows, scrub_spans, scrub_store, store
from muninn.erase_busy import refuse_if_read
from muninn.erase_residue import archive_residue, residue_scan
from muninn.store_maint import clear_unused, maintenance_connection
from muninn.store_mark import forget_clean

__all__ = ["run_scrub", "scrub"]


def _check(text: str) -> None:
    """Refuse a text that is too short to name one thing."""
    if len(text.strip()) < erase.MIN_MATCH:
        raise ValueError(f"text needs at least {erase.MIN_MATCH} characters")


def _changes(
    conn: sqlite3.Connection,
    text: str,
    roots: Mapping[str, Path],
    apply: bool,
) -> dict[str, object]:
    """Count the places that hold the text, and change them if asked."""
    forms = scrub_spans.forms(text)
    texts = scrub_store.event_texts(conn, forms)
    raw_count, raw_ids = scrub_store.raw_lines(conn, forms, text, texts, apply)
    events, sources = scrub_store.events(conn, forms, texts, apply)
    found = scrub_store.places(conn, sources, raw_ids, dict(roots))
    files = scrub_store.files(
        conn, scrub_store.saved_files(conn, found), forms, text, apply
    )
    rows = (
        scrub_rows.columns(conn, forms, apply)
        + scrub_rows.candidates(conn, forms, text, apply)
        + scrub_rows.decisions(conn, forms, text, apply)
    )
    scrub_rows.search_index(conn, forms, apply)
    provider_files = sorted({str(place[4]) for place in found} | set(files))
    return {
        "texts": len(texts),
        "events": events,
        "raw_lines": raw_count,
        "provider_files": provider_files,
        "knowledge_rows": rows,
    }


def _residue(
    conn: sqlite3.Connection, home: Path, text: str
) -> dict[str, object]:
    """Look for the text in every file and table that is left."""
    forms = scrub_spans.forms(text)
    needles = [form.encode("utf-8", "surrogatepass") for form in forms]
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    left = residue_scan(home, needles)
    if archive_residue(conn, needles):
        left.append("raw_line")
    left += [f"table:{name}" for name in scrub_rows.left_over(conn, forms)]
    return clear_unused(conn, home, left, lambda: residue_scan(home, needles))


def scrub(
    conn: sqlite3.Connection,
    *,
    home: Path,
    text: str,
    yes: bool = False,
    env: Mapping[str, str] = os.environ,
) -> dict[str, object]:
    """Scrub one text under the caller's writer lock.

    Args:
        conn: Read-write connection, with the writer lock held.
        home: Data directory.
        text: The text to scrub. It has at least four characters.
        yes: True changes the store. False counts only.
        env: Environment, for provider roots.

    Returns:
        Counts and paths only, never the text.

    Raises:
        ValueError: If the text is too short.
    """
    _check(text)
    roots = ingest.default_roots(env)
    if not yes:
        out = _changes(conn, text, roots, False)
        return {"dry_run": True, "texts": out.pop("texts"), **out} | (
            erase.aside_report(home)
        )
    forget_clean(home)
    try:
        with refuse_if_read():
            conn.execute("BEGIN IMMEDIATE")
            out = _changes(conn, text, roots, True)
            conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            with suppress(BaseException):
                conn.execute("ROLLBACK")
        raise
    return (
        {"dry_run": False, **out}
        | erase.aside_report(home)
        | _residue(conn, home, text)
    )


def run_scrub(
    home: Path,
    text: str,
    *,
    yes: bool,
    wait_s: float,
    env: Mapping[str, str] = os.environ,
) -> dict[str, object]:
    """Take the writer lock, then scrub.

    Args:
        home: Data directory.
        text: The text to scrub.
        yes: True changes the store.
        wait_s: How long to wait for the writer lock.
        env: Environment, for provider roots.

    Returns:
        Counts and paths only, never the text.
    """
    _check(text)
    with ExitStack() as resources:
        if yes:
            opened = maintenance_connection(home, wait_s=wait_s)
            with refuse_if_read():
                conn = resources.enter_context(opened)
        else:
            resources.enter_context(store.writer_lock(home, wait_s=wait_s))
            conn = store.connect_rw(store.db_path(home))
            resources.callback(conn.close)
        return scrub(conn, home=home, text=text, yes=yes, env=env)
