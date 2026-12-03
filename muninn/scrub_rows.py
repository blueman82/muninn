"""Scrub the governed rows: knowledge, learning and decisions.

Each function counts the rows that hold a form. With ``apply`` set it
also changes them in the caller's transaction.
"""

from __future__ import annotations

import sqlite3
import time

from muninn import scrub_spans
from muninn.decision_candidates import candidate_digest
from muninn.decision_models import Candidate
from muninn.scrub_store import Forms, replace_forms

# Content columns that a scrub changes with SQL ``replace``.
COLUMNS = (
    ("review_attempt", "requested_json"),
    ("review_attempt", "observed_json"),
    ("review_call", "requested_json"),
    ("review_call", "observed_json"),
    ("review_evidence", "excerpt"),
    ("knowledge", "retracted_reason"),
    ("knowledge_version", "content_json"),
    ("knowledge_version", "reason"),
    ("knowledge_version", "expiry_json"),
    ("knowledge_claim", "text"),
    ("unresolved", "item_json"),
    ("review_receipt", "applied_json"),
    ("review_receipt", "unresolved_json"),
    ("review_receipt", "no_change_reason"),
)


def _holds(column: str, forms: Forms) -> str:
    """Return a SQL test that a column holds any form."""
    return " OR ".join(f"instr({column}, ?) > 0" for _ in forms)


def _replace(column: str, forms: Forms) -> str:
    """Return a SQL expression that replaces each form in a column."""
    expr = column
    for _ in forms:
        expr = f"replace({expr}, ?, ?)"
    return expr


def columns(conn: sqlite3.Connection, forms: Forms, apply: bool) -> int:
    """Count and change the content columns that hold a form.

    Args:
        conn: Writer connection inside the caller's transaction.
        forms: The forms of the text to scrub.
        apply: True changes the rows.

    Returns:
        The number of rows that hold a form.
    """
    total = 0
    pairs = [arg for form in forms for arg in (form, scrub_spans.SCRUBBED)]
    for table, column in COLUMNS:
        test = _holds(column, forms)
        total += conn.execute(
            f"SELECT count(*) FROM {table} WHERE {test}", forms
        ).fetchone()[0]
        if apply:
            conn.execute(
                f"UPDATE {table} SET {column} = {_replace(column, forms)}"
                f" WHERE {test}",
                [*pairs, *forms],
            )
    return total


def _record(
    conn: sqlite3.Connection, kind: str, ident: str, text: str, digest: str
) -> None:
    """Insert the scrub record that lets a trigger accept the change."""
    conn.execute(
        "INSERT INTO scrub_record(kind, subject, digest, text_sha256,"
        " created_at) VALUES (?,?,?,?,?)",
        (kind, ident, digest, scrub_spans.sha256_text(text), time.time()),
    )


def candidates(
    conn: sqlite3.Connection, forms: Forms, text: str, apply: bool
) -> int:
    """Count and change the candidate payloads that hold a form.

    Args:
        conn: Writer connection inside the caller's transaction.
        forms: The forms of the text to scrub.
        text: The text to scrub, for the hash in each scrub record.
        apply: True changes the rows.

    Returns:
        The number of candidates that hold a form.
    """
    rows = conn.execute(
        f"SELECT id, payload_json FROM memory_candidate WHERE "
        f"{_holds('payload_json', forms)}",
        forms,
    ).fetchall()
    for ident, payload in rows if apply else ():
        new = replace_forms(payload, forms)
        value = Candidate.model_validate_json(new).model_dump(mode="json")
        _record(conn, "candidate", ident, text, candidate_digest(value))
        conn.execute(
            "UPDATE memory_candidate SET payload_json = ? WHERE id = ?",
            (new, ident),
        )
    return len(rows)


def decisions(
    conn: sqlite3.Connection, forms: Forms, text: str, apply: bool
) -> int:
    """Count and change the decision locators that hold a form.

    Args:
        conn: Writer connection inside the caller's transaction.
        forms: The forms of the text to scrub.
        text: The text to scrub, for the hash in each scrub record.
        apply: True changes the rows.

    Returns:
        The number of decisions that hold a form.
    """
    rows = conn.execute(
        f"SELECT id, locator_json FROM memory_decision WHERE "
        f"{_holds('locator_json', forms)}",
        forms,
    ).fetchall()
    for ident, locator in rows if apply else ():
        _record(conn, "decision", ident, text, "")
        conn.execute(
            "UPDATE memory_decision SET locator_json = ? WHERE id = ?",
            (replace_forms(locator, forms), ident),
        )
    return len(rows)


def search_index(conn: sqlite3.Connection, forms: Forms, apply: bool) -> int:
    """Count and change the knowledge search rows that hold a form.

    Args:
        conn: Writer connection inside the caller's transaction.
        forms: The forms of the text to scrub.
        apply: True changes the rows.

    Returns:
        The number of rows that hold a form.
    """
    rows = conn.execute(
        f"SELECT rowid, knowledge_id, revision, text FROM knowledge_fts"
        f" WHERE {_holds('text', forms)}",
        forms,
    ).fetchall()
    for rowid, ident, revision, text in rows if apply else ():
        conn.execute("DELETE FROM knowledge_fts WHERE rowid = ?", (rowid,))
        conn.execute(
            "INSERT INTO knowledge_fts(rowid, knowledge_id, revision, text)"
            " VALUES (?,?,?,?)",
            (rowid, ident, revision, replace_forms(text, forms)),
        )
    return len(rows)


def left_over(conn: sqlite3.Connection, forms: Forms) -> list[str]:
    """Name each table column that still holds a form.

    Args:
        conn: Any connection to the store.
        forms: The forms of the scrubbed text.

    Returns:
        ``table.column`` for each text column with a match.
    """
    found: list[str] = []
    tables = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
        " AND name NOT LIKE '%\\_fts%' ESCAPE '\\'"
        " AND name NOT IN ('scrub_record') AND sql NOT LIKE 'CREATE VIRTUAL%'"
        " AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\'"
    ).fetchall()
    for (table,) in tables:
        for info in conn.execute(f'PRAGMA table_info("{table}")').fetchall():
            column = f'"{info[1]}"'
            if conn.execute(
                f"SELECT 1 FROM \"{table}\" WHERE typeof({column}) = 'text'"
                f" AND ({_holds(column, forms)}) LIMIT 1",
                forms,
            ).fetchone():
                found.append(f"{table}.{info[1]}")
    return found
