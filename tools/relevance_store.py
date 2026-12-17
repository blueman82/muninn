"""The store of the relevance measure: a copy, a fixture and a CLI runner.

The measure works only on a store in its own temp folder. It copies the
store of a person, or it builds a store from the synthetic fixture.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sqlite3
from collections.abc import Generator, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from muninn import cli, store
from muninn.review_items import admit_owners
from muninn.review_request_views import request_view

# The tables that hold a knowledge ID. A fixture note gets a fixed ID in
# each of them, so that two runs print the same IDs.
_KNOWLEDGE_COLUMNS = (
    ("knowledge", "id"),
    ("knowledge_version", "knowledge_id"),
    ("knowledge_claim", "knowledge_id"),
    ("knowledge_support", "knowledge_id"),
    ("knowledge_fts", "knowledge_id"),
)
# Each planned fault of a fixture note changes the temp store in one way.
_FAULT_SQL = {
    "evidence_not_live": "UPDATE review_evidence SET state='changed'",
    "line_missing": "UPDATE review_evidence SET line=100000",
    "line_changed": "UPDATE review_evidence SET line_sha256='"
    + "0" * 64
    + "'",
    "excerpt_missing": "UPDATE review_evidence SET excerpt='zqfaultexcerpt'",
}
# The stop handler of the measure records each stop signal here. A
# ``muninn`` command can catch the ``SystemExit`` of the handler, so the
# runner raises it again after the command.
STOPPED: list[int] = []
_CITED = (
    " WHERE id IN (SELECT evidence_id FROM knowledge_support"
    " WHERE knowledge_id=?)"
)


def copy_store(source: Path, target: Path) -> None:
    """Copy a store with the SQLite backup function.

    Args:
        source: The store file. The copy opens it read-only.
        target: The new file.
    """
    uri = f"{source.resolve().as_uri()}?mode=ro"
    with (
        contextlib.closing(sqlite3.connect(uri, uri=True)) as src,
        contextlib.closing(sqlite3.connect(target)) as dst,
    ):
        src.backup(dst)


class Runner:
    """Run ``muninn`` commands in this process, as from a given folder.

    The process works from a folder that is gone. Then the CLI takes its
    folder from ``PWD``, also for a project folder that is not on this
    computer.
    """

    def __init__(
        self, home: Path, roots: Mapping[str, str], gone: Path
    ) -> None:
        """Set the environment of the commands.

        Args:
            home: The temp data folder.
            roots: The transcript roots.
            gone: A new empty folder. The call removes it.
        """
        self.home = home
        os.environ["MUNINN_HOME"] = str(home)
        os.environ["MUNINN_ROOTS"] = json.dumps(dict(roots))
        # The measure writes no call log of its own commands.
        os.environ["MUNINN_NO_CALLLOG"] = "1"
        for name in ("CLAUDE_CODE_SESSION_ID", "CODEX_SESSION_ID"):
            os.environ.pop(name, None)
        os.environ.pop("CODEX_THREAD_ID", None)
        os.chdir(gone)
        gone.rmdir()

    def run(self, argv: Sequence[str], cwd: str = "/") -> dict[str, Any]:
        """Run one command and parse its answer.

        Args:
            argv: The arguments after ``muninn``.
            cwd: The folder of the command.

        Returns:
            The JSON answer, or an empty dict for no JSON answer.

        Raises:
            SystemExit: If a stop signal came during the command.
        """
        os.environ["PWD"] = cwd
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            cli.main(list(argv))
        if STOPPED:
            raise SystemExit(128 + STOPPED[0])
        try:
            found = json.loads(text.getvalue())
        except ValueError:
            return {}
        return cast("dict[str, Any]", found) if isinstance(found, dict) else {}


def _owner_evidence(home: Path, request: str) -> dict[str, str]:
    """Store the owner messages of a request as its evidence.

    Args:
        home: The temp data folder.
        request: The request ID.

    Returns:
        The evidence ID of each cited prompt REF.
    """
    with (
        store.writer_lock(home),
        contextlib.closing(store.connect_rw(store.db_path(home))) as conn,
    ):
        row = conn.execute(
            "SELECT * FROM review_request WHERE id=?", (request,)
        ).fetchone()
        owners = admit_owners(conn, home, request_view(row))
    return {ref: owner.records[0].id for ref, owner in owners.items()}


def _propose(
    runner: Runner, raw: Path, thread: str, notes: list[dict[str, Any]]
) -> list[str]:
    """Write the notes of one thread through the checked writer.

    Args:
        runner: The CLI runner.
        raw: The temp folder of the measure.
        thread: ``provider:thread_id`` of the cited prompts.
        notes: The fixture notes of that thread.

    Returns:
        The knowledge IDs, in the order of the notes.

    Raises:
        ValueError: If the request or the proposal fails.
    """
    request = runner.run(["learn", "request", "--session", thread])
    if "id" not in request:
        raise ValueError("fixture_request_failed")
    evidence = _owner_evidence(runner.home, request["id"])
    changes = [
        {
            "action": "add",
            "form": "note",
            "kind": note["kind"],
            "scope": request["scope"],
            "content": note["content"],
            "conditions": [],
            "evidence_refs": [evidence[note["event"]]],
            "reason": "A synthetic fixture note.",
        }
        for note in notes
    ]
    path = raw / "proposal.json"
    path.write_text(
        json.dumps(
            {
                "request_id": request["id"],
                "result": {
                    "schema_version": 1,
                    "changes": changes,
                    "unresolved": [],
                    "no_change_reason": None,
                },
            }
        )
    )
    receipt = runner.run(["know", "propose", "--input", str(path)])
    applied = receipt.get("applied")
    if not isinstance(applied, list):
        raise ValueError("fixture_proposal_failed")
    entries = cast("list[dict[str, Any]]", applied)
    return [str(entry["knowledge_id"]) for entry in entries]


def _fix_note(
    conn: sqlite3.Connection, ident: str, note: dict[str, Any]
) -> None:
    """Give a stored note a fixed ID and its planned fault.

    Args:
        conn: A plain connection to the temp store.
        ident: The ID that the writer gave.
        note: The fixture note.
    """
    digest = hashlib.sha256(f"{note['event']}\n{note['content']}".encode())
    fixed = "K_" + digest.hexdigest()[:32]
    for table, column in _KNOWLEDGE_COLUMNS:
        conn.execute(
            f"UPDATE {table} SET {column}=? WHERE {column}=?", (fixed, ident)
        )
    fault = note.get("fault")
    if fault == "claim_unsupported":
        conn.execute(
            "UPDATE knowledge_claim SET text='zqfault zqclaim zqwords'"
            " WHERE knowledge_id=?",
            (fixed,),
        )
    elif fault is not None:
        conn.execute(_FAULT_SQL[fault] + _CITED, (fixed,))


def build_fixture(fixture: Path, raw: Path, runner: Runner) -> None:
    """Ingest the fixture transcripts and store its notes.

    Args:
        fixture: The fixture folder with ``cases.json``.
        raw: The temp folder of the measure.
        runner: The CLI runner of the temp store.
    """
    runner.run(["learn", "on"])
    runner.run(["ingest"])
    notes: list[dict[str, Any]] = json.loads(
        (fixture / "cases.json").read_text()
    )["notes"]
    threads: dict[str, list[dict[str, Any]]] = {}
    for note in notes:
        thread = note["event"].rsplit(":", 1)[0]
        threads.setdefault(thread, []).append(note)
    stored: list[tuple[str, dict[str, Any]]] = []
    for thread, group in threads.items():
        idents = _propose(runner, raw, thread, group)
        stored.extend(zip(idents, group, strict=True))
    path = store.db_path(runner.home)
    with contextlib.closing(sqlite3.connect(path)) as conn:
        for ident, note in stored:
            _fix_note(conn, ident, note)
        conn.commit()


@contextlib.contextmanager
def read_conn(home: Path) -> Generator[sqlite3.Connection]:
    """Open the temp store read-only.

    Args:
        home: The temp data folder.

    Yields:
        The read connection.
    """
    with contextlib.closing(store.connect_ro(store.db_path(home))) as conn:
        yield conn
