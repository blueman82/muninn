"""A faster search keeps the candidate rows of the base commit."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from collections.abc import Generator
from pathlib import Path
from typing import Any, cast

from muninn import store
from muninn.query.constants import TOOL_OUTPUT
from muninn.query.hits import CANDIDATES
from muninn.query.ranked import (
    TOOL_OUTPUT_CANDIDATES,
    SearchArgs,
    candidate_rows,
)
from muninn.query.terms import fts_terms

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "relevance"
BASE_COMMIT = "29c175bd"
ALPHA = "-nonexistent-muninn-fixture-alpha"
ALPHA_CWD = "/nonexistent-muninn-fixture/alpha"
CROWD = "-nonexistent-muninn-fixture-crowd"
CROWD_CWD = "/nonexistent-muninn-fixture/crowd"
CROWD_SESSION = "0c0c0c0c-0000-4000-8000-000000000001"
# More copies than candidates, so a cut before the filters loses rows.
COPIES = CANDIDATES + 40
# The child runs ``candidate_rows`` of the base commit on the same store.
CHILD = """
import json, sys
from pathlib import Path
from muninn import store
from muninn.query.ranked import candidate_rows
conn = store.connect_ro(store.db_path(Path(sys.argv[1])))
out = []
for case in json.loads(sys.stdin.read()):
    args = dict(case["args"])
    if "kinds" in args:
        args["kinds"] = set(args["kinds"])
    found = candidate_rows(conn, case["fts"], args, case["limit"])
    out.append({
        "keys": list(found.rows[0].keys()) if found.rows else [],
        "rows": [list(row) for row in found.rows],
    })
conn.close()
print(json.dumps(out))
"""


def clean_env(raw: Path) -> dict[str, str]:
    """Return an environment with no Muninn setting of the caller.

    Args:
        raw: The temp folder. It gets ``home``.

    Returns:
        The environment.
    """
    (raw / "home").mkdir(exist_ok=True)
    drop = ("MUNINN_HOME", "MUNINN_ROOTS", "PYTHONPATH")
    env = {k: v for k, v in os.environ.items() if k not in drop}
    return env | {"HOME": str(raw / "home")}


def first_prompt() -> str:
    """Return the text of the first prompt of the first alpha session.

    Returns:
        The prompt text of the fixture.
    """
    path = sorted((FIXTURE / "claude-projects" / ALPHA).glob("*.jsonl"))[0]
    for line in path.read_text().splitlines():
        entry = json.loads(line)
        content = entry.get("message", {}).get("content")
        if entry.get("type") == "user" and isinstance(content, str):
            return content
    raise AssertionError("the fixture has no prompt")


def crowd_lines(text: str) -> str:
    """Return one synthetic session with many copies of one prompt.

    Args:
        text: The prompt text.

    Returns:
        The JSONL text of the session.
    """
    lines = []
    for n in range(COPIES):
        stamp = f"2026-11-01T{n // 3600:02d}:{n // 60 % 60:02d}:{n % 60:02d}"
        lines.append(
            json.dumps(
                {
                    "parentUuid": None,
                    "isSidechain": False,
                    "userType": "external",
                    "cwd": CROWD_CWD,
                    "sessionId": CROWD_SESSION,
                    "version": "0.0.0",
                    "gitBranch": "main",
                    "entrypoint": "cli",
                    "timestamp": stamp + ".000Z",
                    "type": "user",
                    "uuid": f"crowd-{n}",
                    "message": {"role": "user", "content": text},
                    "origin": {"kind": "human"},
                }
            )
        )
    return "\n".join(lines) + "\n"


def ingest(env: dict[str, str]) -> None:
    """Run ``muninn ingest`` of the work copy.

    Args:
        env: The environment with the store and the roots.
    """
    subprocess.run(
        [sys.executable, "-m", "muninn", "ingest"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
        check=True,
    )


@contextlib.contextmanager
def crowded_store() -> Generator[tuple[Path, Path]]:
    """Build a store with a crowd of better or equal rows in another project.

    The crowd goes in first, so its rows have the lower IDs.

    Yields:
        The data folder and the folder with the base package.
    """
    with tempfile.TemporaryDirectory() as text:
        raw = Path(text)
        roots = {
            name: raw / "roots" / name
            for name in ("claude-projects", "codex-sessions")
        }
        for path in roots.values():
            path.mkdir(parents=True)
        crowd = roots["claude-projects"] / CROWD
        crowd.mkdir()
        (crowd / f"{CROWD_SESSION}.jsonl").write_text(
            crowd_lines(first_prompt())
        )
        home = raw / "store"
        home.mkdir()
        env = clean_env(raw) | {
            "MUNINN_HOME": str(home),
            "MUNINN_ROOTS": json.dumps({k: str(v) for k, v in roots.items()}),
        }
        ingest(env)
        for name, path in roots.items():
            shutil.copytree(FIXTURE / name, path, dirs_exist_ok=True)
        ingest(env)
        archive = subprocess.run(
            ["git", "archive", "--format=tar", BASE_COMMIT, "muninn"],
            cwd=ROOT,
            capture_output=True,
            timeout=120,
            check=True,
        )
        base = raw / "base"
        base.mkdir()
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(base, filter="data")
        yield home, base


def variants(root: str, ts: str, cwd: str) -> list[tuple[SearchArgs, int]]:
    """Return the search arguments and limits that the test compares.

    Args:
        root: The session root of a prompt.
        ts: The time of the prompt.
        cwd: The folder of the prompt.

    Returns:
        Pairs of search arguments and a candidate limit.
    """
    recall: SearchArgs = {
        "cwd": cwd,
        "env": {},
        "kinds": {"prompt", "reply"},
        "until": ts,
        "current_session": root,
    }
    wide: SearchArgs = {
        "cwd": cwd,
        "env": {},
        "all_projects": True,
        "kinds": {"prompt", "reply"},
        "until": ts,
        "current_session": root,
    }
    everywhere: SearchArgs = {"cwd": "/", "env": {}, "all_projects": True}
    scoped: SearchArgs = {"cwd": cwd, "env": {}}
    tools: SearchArgs = {
        "cwd": "/",
        "env": {},
        "all_projects": True,
        "kinds": {TOOL_OUTPUT},
    }
    session: SearchArgs = {"cwd": "/", "env": {}, "session": root}
    since: SearchArgs = {
        "cwd": "/",
        "env": {},
        "all_projects": True,
        "since": ts,
    }
    out = [
        (recall, CANDIDATES),
        (wide, CANDIDATES),
        (everywhere, CANDIDATES),
        (scoped, CANDIDATES),
        (tools, TOOL_OUTPUT_CANDIDATES),
        (everywhere, 1),
        (session, CANDIDATES),
        (since, CANDIDATES),
    ]
    for provider in ("claude", "codex"):
        picked: SearchArgs = {
            "cwd": "/",
            "env": {},
            "all_projects": True,
            "provider": provider,
        }
        out.append((picked, CANDIDATES))
    local: SearchArgs = {
        "cwd": cwd,
        "env": {},
        "all_projects": True,
        "origin": "local",
    }
    out.append((local, CANDIDATES))
    return out


def search_args(raw: dict[str, Any]) -> SearchArgs:
    """Return search arguments from their JSON form.

    Args:
        raw: The arguments with ``kinds`` as a list.

    Returns:
        The arguments with ``kinds`` as a set.
    """
    out: dict[str, Any] = dict(raw)
    if "kinds" in out:
        out["kinds"] = set(out["kinds"])
    return cast(SearchArgs, out)


def cases(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return each search of the test, for the prompts of the fixture.

    Args:
        conn: The read connection.

    Returns:
        The MATCH string, the arguments and the limit of each search.
    """
    out: list[dict[str, Any]] = []
    for row in conn.execute(
        "SELECT e.text, s.session_root, e.ts, e.cwd FROM event e"
        " JOIN source s ON s.id = e.source_id"
        " WHERE e.kind = 'prompt' AND e.ts IS NOT NULL"
        " AND (e.cwd IS NULL OR e.cwd != ?) ORDER BY e.id",
        (CROWD_CWD,),
    ):
        fts, _ = fts_terms(conn, str(row[0]))
        if fts is None:
            continue
        for args, limit in variants(str(row[1]), str(row[2]), row[3] or "/"):
            plain: dict[str, Any] = {
                k: v for k, v in args.items() if k != "kinds"
            }
            kinds = args.get("kinds")
            if kinds is not None:
                plain["kinds"] = sorted(kinds)
            out.append({"fts": fts, "args": plain, "limit": limit})
    return out


def base_rows(home: Path, base: Path, todo: list[dict[str, Any]]) -> Any:
    """Run ``candidate_rows`` of the base commit in a child.

    Args:
        home: The data folder.
        base: The folder with the base package.
        todo: The searches.

    Returns:
        The keys and the rows of each search.
    """
    done = subprocess.run(
        [sys.executable, "-B", "-c", CHILD, str(home)],
        cwd=base,
        env=clean_env(base.parent),
        input=json.dumps(todo),
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if done.returncode != 0:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


def as_json(rows: list[sqlite3.Row]) -> Any:
    """Return rows in the form that the child prints.

    Args:
        rows: The rows.

    Returns:
        The rows as JSON lists.
    """
    return json.loads(json.dumps([list(row) for row in rows]))


def without_text(rows: Any, keys: Any) -> list[dict[str, Any]]:
    """Name the values of each row and leave out the text and its id.

    Args:
        rows: The rows as JSON lists.
        keys: The column names, or the rows that have them.

    Returns:
        One mapping for each row.
    """
    if rows and not isinstance(keys[0], str):
        keys = keys[0].keys()
    return [
        {
            k: v
            for k, v in zip(keys, row, strict=True)
            if k not in ("text", "text_id")
        }
        for row in rows
    ]


class CandidateRowsTests(unittest.TestCase):
    """``candidate_rows`` gives the rows of the base commit."""

    def test_rows_equal_the_base_commit(self) -> None:
        with crowded_store() as (home, base):
            conn = store.connect_ro(store.db_path(home))
            try:
                todo = cases(conn)
                expected = base_rows(home, base, todo)
                crowded = 0
                for case, want in zip(todo, expected, strict=True):
                    found = candidate_rows(
                        conn,
                        case["fts"],
                        search_args(case["args"]),
                        case["limit"],
                    )
                    label = json.dumps(case["args"], sort_keys=True)
                    with self.subTest(case=label, limit=case["limit"]):
                        self.assertEqual(
                            without_text(as_json(found.rows), found.rows),
                            without_text(want["rows"], want["keys"]),
                        )
                    crowded += self.cut_loses_rows(conn, case, want)
            finally:
                conn.close()
        self.assertGreater(crowded, 0)

    def cut_loses_rows(
        self,
        conn: sqlite3.Connection,
        case: dict[str, Any],
        want: dict[str, Any],
    ) -> int:
        """Tell if a cut of the plain match before the filters loses rows.

        Args:
            conn: The read connection.
            case: One search.
            want: The base result of the search.

        Returns:
            1 for a scoped search in the alpha project that the cut changes.
        """
        args = case["args"]
        if args.get("all_projects") or args["cwd"] != ALPHA_CWD:
            return 0
        top = {
            int(row[0])
            for row in conn.execute(
                "SELECT event_fts.rowid FROM event_fts"
                " WHERE event_fts MATCH ? ORDER BY bm25(event_fts), rowid"
                " LIMIT ?",
                (case["fts"], case["limit"]),
            )
        }
        found = {int(row[0]) for row in want["rows"]}
        return int(bool(found) and not found <= top)


if __name__ == "__main__":
    unittest.main()
