"""Erase verification: look for what an erase may have left behind.

Erased text is kept only in memory, as short byte needles and as rare search
terms. After the commit the needles are searched for in every file under the
data directory and the rare terms in the FTS vocabularies.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from muninn import platform_io, store, store_text
from muninn.erase_collect import Target

NEEDLES, NEEDLE_BYTES = 50, 48
# A shorter head would match unrelated bytes and report false residue.
MIN_NEEDLE_BYTES = 12
# A term in more erased documents than this is ordinary vocabulary, not
# something that identifies the erased text.
RARE_MAX_DOCS = 3


def _texts(conn: sqlite3.Connection, target: Target) -> list[str]:
    """Return the texts about to be erased; they live in memory only."""
    texts = [
        r[0]
        for ident in target.events
        for r in conn.execute("SELECT text FROM event WHERE id=?", (ident,))
    ]
    for table, column, ids in (
        ("review_evidence", "excerpt", target.review.evidence),
        ("knowledge", "retracted_reason", target.knowledge),
        ("unresolved", "item_json", target.review.unresolved),
    ):
        texts.extend(
            r[0]
            for ident in ids
            for r in conn.execute(
                f"SELECT {column} FROM {table} WHERE id=? AND {column} IS "
                f"NOT NULL",
                (ident,),
            )
        )
    for table, column, ids in (
        ("memory_candidate", "payload_json", target.review.candidates),
        ("memory_decision", "locator_json", target.review.decisions),
    ):
        texts.extend(
            row[0]
            for ident in ids
            for row in conn.execute(
                f"SELECT j.atom FROM {table} c,json_tree(c.{column}) j "
                "WHERE c.id=? AND j.type='text'",
                (ident,),
            )
        )
    texts.extend(
        r[0]
        for ident in target.review.requests
        for r in conn.execute(
            "SELECT no_change_reason FROM review_receipt WHERE "
            "request_id=? AND no_change_reason IS NOT NULL",
            (ident,),
        )
    )
    for ident, revision in target.review.versions:
        texts.extend(
            r[0]
            for r in conn.execute(
                "SELECT content_json FROM knowledge_version WHERE "
                "knowledge_id=? AND revision=? "
                "UNION ALL SELECT reason FROM knowledge_version WHERE "
                "knowledge_id=? AND revision=? "
                "UNION ALL SELECT expiry_json FROM knowledge_version "
                "WHERE knowledge_id=? AND revision=? "
                "UNION ALL SELECT text FROM knowledge_claim WHERE "
                "knowledge_id=? AND revision=?",
                (
                    ident,
                    revision,
                    ident,
                    revision,
                    ident,
                    revision,
                    ident,
                    revision,
                ),
            )
            if r[0] is not None
        )
    return texts


def pick_needles(conn: sqlite3.Connection, target: Target) -> list[bytes]:
    """Pick byte needles that identify the texts about to be erased.

    Args:
        conn: Read connection, used before the erase runs.
        target: The plan.

    Returns:
        The first 48 bytes of up to 50 distinct texts, longest text first.
    """
    return needles_of(_texts(conn, target))


def needles_of(texts: list[str]) -> list[bytes]:
    """Pick byte needles from texts about to be erased.

    Args:
        texts: The texts, which live in memory only.

    Returns:
        The first 48 bytes of up to 50 distinct texts, longest text first.
    """
    found: list[bytes] = []
    for text in sorted(texts, key=len, reverse=True):
        # surrogatepass: stored text may hold lone surrogates from a
        # transcript, which strict UTF-8 refuses to encode.
        head = text.encode("utf-8", "surrogatepass")[:NEEDLE_BYTES]
        if len(head) >= MIN_NEEDLE_BYTES and head not in found:
            found.append(head)
        if len(found) == NEEDLES:
            break
    return found


def still_stored(conn: sqlite3.Connection, needle: bytes) -> bool:
    """Tell whether a surviving row holds the same bytes.

    This happens when the same prompt was typed in an erased and a kept
    session; such a needle is not residue.

    Args:
        conn: Connection used to read the stored rows.
        needle: Bytes to look for.

    Returns:
        True if any surviving transcript, archived raw line or governed
        content has the bytes.
    """
    if archive_residue(conn, [needle]):
        return True
    for table, column in (
        ("event_text", "text"),
        ("memory_candidate", "payload_json"),
        ("memory_decision", "locator_json"),
        ("knowledge", "retracted_reason"),
        ("knowledge_version", "content_json"),
        ("knowledge_version", "reason"),
        ("knowledge_version", "expiry_json"),
        ("knowledge_claim", "text"),
        ("review_evidence", "excerpt"),
        ("review_receipt", "no_change_reason"),
        ("unresolved", "item_json"),
    ):
        # CAST to BLOB so instr compares bytes, matching the needle.
        if conn.execute(
            f"SELECT 1 FROM {table} WHERE instr(CAST({column} AS BLOB), ?)"
            " LIMIT 1",
            (needle,),
        ).fetchone():
            return True
    return False


def archive_residue(conn: sqlite3.Connection, needles: list[bytes]) -> int:
    """Count the archived raw lines that still hold a needle.

    The archive holds compressed lines, so a scan of the file bytes cannot
    see them.

    Args:
        conn: Connection used to read the archive.
        needles: Byte strings to look for.

    Returns:
        How many ``raw_line`` rows hold a needle after decompression.
    """
    if not needles:
        return 0
    return sum(
        any(needle in body for needle in needles)
        for _, body in store_text.raw_lines(conn)
    )


def _vocab(conn: sqlite3.Connection, table: str, kind: str) -> str:
    """Create (once per connection) an fts5vocab table; return its name."""
    name = f"muninn_{kind}_{table}"
    conn.execute(
        f"CREATE VIRTUAL TABLE IF NOT EXISTS temp.{name}"
        f" USING fts5vocab(main, {table}, {kind})"
    )
    return f"temp.{name}"


def _load_doc_ids(conn: sqlite3.Connection, ids: list[int]) -> None:
    """Fill the temp table that the vocabulary join filters on."""
    conn.execute(
        "CREATE TEMP TABLE IF NOT EXISTS muninn_erase_doc"
        " (id INTEGER PRIMARY KEY)"
    )
    conn.execute("DELETE FROM temp.muninn_erase_doc")
    conn.executemany(
        "INSERT OR IGNORE INTO temp.muninn_erase_doc(id) VALUES (?)",
        [(i,) for i in ids],
    )


def _rare_in(conn: sqlite3.Connection, table: str, ids: list[int]) -> set[str]:
    """Terms of one FTS table found only in a few of the given documents.

    A term counts as rare when at most ``RARE_MAX_DOCS`` documents hold it
    and all of them are among ``ids``.

    Args:
        conn: Connection that reads main and can write TEMP objects.
        table: FTS table name.
        ids: Document ids that are being erased.

    Returns:
        The rare terms.
    """
    _load_doc_ids(conn, ids)
    instance, row = (
        _vocab(conn, table, "instance"),
        _vocab(conn, table, "row"),
    )
    counts = conn.execute(
        f"SELECT v.term, count(DISTINCT v.doc) FROM {instance} v"
        " JOIN temp.muninn_erase_doc d ON d.id = v.doc GROUP BY v.term"
    ).fetchall()
    rare: set[str] = set()
    for term, erased in counts:
        if erased > RARE_MAX_DOCS:
            continue
        # The term is exclusive to the erased documents only if the whole
        # index holds it in no more documents than the erased ones.
        df = conn.execute(
            f"SELECT doc FROM {row} WHERE term = ?", (term,)
        ).fetchone()
        if df is not None and df[0] == erased:
            rare.add(term)
    return rare


def rare_terms(
    conn: sqlite3.Connection,
    event_ids: list[int],
    knowledge_ids: list[int],
) -> dict[str, set[str]]:
    """Find terms that only the erased documents contain.

    The terms stay in memory and are never stored, so they cannot become
    residue themselves.

    Args:
        conn: Connection used before the erase runs. Main is only read;
            TEMP tables are created and filled.
        event_ids: Event rows about to be deleted.
        knowledge_ids: Knowledge FTS rowids about to be scrubbed.

    Returns:
        Per FTS table, the terms in at most three documents, all erased.
    """
    rare: dict[str, set[str]] = {}
    for table, ids in (
        ("event_fts", event_ids),
        ("knowledge_fts", knowledge_ids),
    ):
        rare[table] = _rare_in(conn, table, ids) if ids else set()
    return rare


def vocab_left(conn: sqlite3.Connection, rare: dict[str, set[str]]) -> int:
    """Count the rare terms an FTS index still knows after the erase.

    Args:
        conn: Connection after the commit.
        rare: Output of ``rare_terms``.

    Returns:
        How many terms remain; 0 means the indexes are clean.
    """
    left = 0
    for table, terms in rare.items():
        if terms:
            row = _vocab(conn, table, "row")
            left += sum(
                conn.execute(
                    f"SELECT 1 FROM {row} WHERE term = ?", (term,)
                ).fetchone()
                is not None
                for term in terms
            )
    return left


def residue_scan(home: Path, needles: list[bytes]) -> list[str]:
    """Search the data directory for erased bytes.

    The scan covers every regular file, the SQLite journal included, because
    deleted text can linger in a rollback journal. Symlinks are skipped so
    the scan never reads outside ``home``. Whole files are read; revisit
    with a streaming scan if databases grow far beyond the doctor's size
    warning.

    Args:
        home: Data directory.
        needles: Byte strings to look for.

    Returns:
        Paths relative to ``home`` of files holding any needle.
    """
    if not needles:
        return []
    hits: list[str] = []
    # Empty files cannot hold residue; reading a native locked range can fail
    # even beyond EOF, so avoid that unnecessary read while holding the lock.
    for path in sorted(home.rglob("*")):
        if path.is_file() and not path.is_symlink():
            discovered = path.lstat()
            if not discovered.st_size:
                continue
            with platform_io.open_regular(
                path, root=home, expected=discovered
            ) as handle:
                data = handle.read()
            if any(needle in data for needle in needles):
                hits.append(path.relative_to(home).as_posix())
    return hits


def aside_files(home: Path) -> list[str]:
    """Return the store copies set aside, by absolute path.

    These are unreadable and recovery stores a rebuild kept, and upgrade
    copies the installer left. Erase cannot scrub them (the first are not valid
    databases, the second is a frozen copy), so they may still hold erased
    text until the owner removes them.

    Args:
        home: Data directory.

    Returns:
        Sorted paths of unreadable, recovery and pre-upgrade store copies.
    """
    return sorted(
        str(p)
        for prefix in (
            store.UNREADABLE_PREFIX,
            store.PRE_UPGRADE_PREFIX,
            store.RECOVERY_PREFIX,
        )
        for p in home.glob(f"{prefix}*")
        if p.is_file() and not p.is_symlink()
    )
