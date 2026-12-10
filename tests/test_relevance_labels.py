"""Labels of the recall trial: the sample order and the rating labels."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from functools import cache
from pathlib import Path
from typing import Any

from tools.relevance_context import labelled_first
from tools.relevance_metrics import merge_labels, rating_labels

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "relevance"
UNKNOWN = "K_" + "f" * 32
# The child builds the fixture store as the measure does. Its Runner
# changes the folder and the environment, so it runs in its own process.
SCRIPT = """
import contextlib, json, os, shutil, sqlite3, sys, tempfile
sys.path.insert(0, sys.argv[2])
from pathlib import Path
from muninn import store
from tools.relevance_recall import cited_roots
from tools.relevance_store import Runner, build_fixture, read_conn
fixture = Path(sys.argv[1])
CITED = (
    "SELECT r.state FROM knowledge_support k"
    " JOIN review_evidence r ON r.id=k.evidence_id WHERE k.knowledge_id=?"
)
with tempfile.TemporaryDirectory() as text:
    raw = Path(text)
    roots = {}
    for name in ("claude-projects", "codex-sessions"):
        target = raw / "roots" / name
        shutil.copytree(fixture / name, target)
        roots[name] = str(target)
    home = raw / "home"
    home.mkdir()
    gone = raw / "gone"
    gone.mkdir()
    runner = Runner(home, roots, gone)
    build_fixture(fixture, raw, runner)
    path = store.db_path(home)
    with contextlib.closing(sqlite3.connect(path)) as rw:
        live = [
            str(r[0])
            for r in rw.execute("SELECT id FROM knowledge ORDER BY id")
            if {s[0] for s in rw.execute(CITED, (r[0],))} == {"live"}
        ]
        erased = live[0]
        rw.execute(
            "UPDATE review_evidence SET state='erased' WHERE id IN"
            " (SELECT evidence_id FROM knowledge_support"
            " WHERE knowledge_id=?)",
            (erased,),
        )
        rw.commit()
    with read_conn(home) as conn:
        ids = [str(r[0]) for r in conn.execute("SELECT id FROM knowledge")]
        found = cited_roots(conn, [*ids, sys.argv[3]])
        threads = {
            f"{r[0]}:{r[1]}": str(r[2])
            for r in conn.execute(
                "SELECT provider, thread_id, session_root FROM source"
            )
        }
        states = {
            i: sorted({str(s[0]) for s in conn.execute(CITED, (i,))})
            for i in ids
        }
    os.chdir(sys.argv[2])
print(json.dumps({
    "found": {k: sorted(v) for k, v in found.items()},
    "threads": threads,
    "ids": sorted(ids),
    "states": states,
    "erased": erased,
}))
"""


def digest(ref: str) -> str:
    """Return the SHA-256 hex of a ref.

    Args:
        ref: The ref.

    Returns:
        The hex digest.
    """
    return hashlib.sha256(ref.encode()).hexdigest()


def note_id(note: dict[str, Any]) -> str:
    """Return the fixed ID of a fixture note.

    Args:
        note: A note of ``cases.json``.

    Returns:
        The knowledge ID that the measure gives the note.
    """
    text = f"{note['event']}\n{note['content']}"
    return "K_" + digest(text)[:32]


@cache
def fixture_roots() -> dict[str, Any]:
    """Build the fixture store in a child and read its cited roots.

    Returns:
        The cited roots, the root of each thread and the stored IDs.
    """
    with tempfile.TemporaryDirectory() as text:
        raw = Path(text)
        for name in ("home", "tmp"):
            (raw / name).mkdir()
        env = {
            key: value
            for key, value in os.environ.items()
            if key not in ("MUNINN_HOME", "MUNINN_ROOTS", "TMPDIR")
        }
        env |= {"HOME": str(raw / "home"), "TMPDIR": str(raw / "tmp")}
        done = subprocess.run(
            [
                sys.executable,
                "-c",
                SCRIPT,
                str(FIXTURE),
                str(ROOT),
                UNKNOWN,
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
    if done.returncode != 0:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout.strip().splitlines()[-1])


class LabelledFirstTests(unittest.TestCase):
    """The sample of the recall trial takes the labelled items first."""

    def test_labelled_items_come_first_in_hash_order(self) -> None:
        items = ["a", "b", "c", "d", "e"]
        marked = {"b", "d"}
        got = labelled_first(items, lambda x: x, lambda x: x in marked, 5)
        first = sorted(marked, key=digest)
        rest = sorted(set(items) - marked, key=digest)
        self.assertEqual(got, first + rest)

    def test_limit_cuts_after_the_labelled_items(self) -> None:
        items = ["a", "b", "c", "d", "e"]
        marked = {"b", "d"}
        got = labelled_first(items, lambda x: x, lambda x: x in marked, 3)
        rest = sorted(set(items) - marked, key=digest)
        self.assertEqual(got, sorted(marked, key=digest) + rest[:1])

    def test_limit_below_the_labelled_count_keeps_only_labelled(self) -> None:
        items = ["a", "b", "c", "d", "e"]
        marked = {"a", "c", "e"}
        got = labelled_first(items, lambda x: x, lambda x: x in marked, 2)
        self.assertEqual(got, sorted(marked, key=digest)[:2])

    def test_ref_gives_the_sort_key(self) -> None:
        items = [("x", 1), ("y", 2), ("z", 3)]
        got = labelled_first(
            items, lambda item: item[0], lambda item: item[1] == 3, 3
        )
        rest = sorted(["x", "y"], key=digest)
        self.assertEqual([item[0] for item in got], ["z", *rest])

    def test_no_labelled_item_gives_the_plain_sample(self) -> None:
        items = ["p", "q", "r", "s"]
        got = labelled_first(items, lambda x: x, lambda _: False, 2)
        self.assertEqual(got, sorted(items, key=digest)[:2])

    def test_empty_items_give_an_empty_sample(self) -> None:
        got = labelled_first([], lambda x: x, lambda _: True, 3)
        self.assertEqual(got, [])


class RatingLabelsTests(unittest.TestCase):
    """The rating labels come from the cited roots of useful items."""

    def test_union_of_cited_roots_without_the_root_itself(self) -> None:
        cited = {"K1": {"s0", "s1"}, "K2": {"s2"}}
        got = rating_labels([("s1", {"K1", "K2"})], cited)
        self.assertEqual(got, {"s1": {"s0", "s2"}})

    def test_unknown_ids_give_no_key(self) -> None:
        got = rating_labels([("s1", {"K9"})], {"K1": {"s0"}})
        self.assertEqual(got, {})

    def test_only_the_own_root_gives_no_key(self) -> None:
        got = rating_labels([("s1", {"K1"})], {"K1": {"s1"}})
        self.assertEqual(got, {})

    def test_no_useful_ids_give_no_key(self) -> None:
        got = rating_labels([("s1", set[str]())], {"K1": {"s0"}})
        self.assertEqual(got, {})

    def test_two_cases_of_one_root_join(self) -> None:
        cited = {"K1": {"s0"}, "K2": {"s2"}}
        got = rating_labels([("s1", {"K1"}), ("s1", {"K2"})], cited)
        self.assertEqual(got, {"s1": {"s0", "s2"}})

    def test_each_root_gets_its_own_set(self) -> None:
        cited = {"K1": {"s0"}, "K2": {"s3"}}
        got = rating_labels([("s1", {"K1"}), ("s2", {"K2"})], cited)
        self.assertEqual(got, {"s1": {"s0"}, "s2": {"s3"}})

    def test_inputs_do_not_change(self) -> None:
        cited = {"K1": {"s0", "s1"}}
        useful = {"K1"}
        rating_labels([("s1", useful)], cited)
        self.assertEqual(cited, {"K1": {"s0", "s1"}})
        self.assertEqual(useful, {"K1"})


class MergeLabelsTests(unittest.TestCase):
    """Two label maps join key by key."""

    def test_union_of_each_key(self) -> None:
        first = {"s1": {"a"}, "s2": {"b"}}
        second = {"s1": {"c"}, "s3": {"d"}}
        got = merge_labels(first, second)
        self.assertEqual(got, {"s1": {"a", "c"}, "s2": {"b"}, "s3": {"d"}})

    def test_empty_maps_give_an_empty_map(self) -> None:
        self.assertEqual(merge_labels({}, {}), {})

    def test_inputs_do_not_change(self) -> None:
        first = {"s1": {"a"}}
        second = {"s1": {"b"}}
        merge_labels(first, second)
        self.assertEqual(first, {"s1": {"a"}})
        self.assertEqual(second, {"s1": {"b"}})


class CitedRootsTests(unittest.TestCase):
    """The cited roots of the knowledge items of the fixture store."""

    def test_each_note_maps_to_the_root_of_its_thread(self) -> None:
        out = fixture_roots()
        notes = json.loads((FIXTURE / "cases.json").read_text())["notes"]
        self.assertEqual(out["ids"], sorted(note_id(n) for n in notes))
        for note in notes:
            thread = note["event"].rsplit(":", 1)[0]
            with self.subTest(note=note_id(note)):
                self.assertEqual(
                    out["found"][note_id(note)], [out["threads"][thread]]
                )

    def test_a_cited_row_counts_in_each_state(self) -> None:
        out = fixture_roots()
        seen = {state for found in out["states"].values() for state in found}
        self.assertEqual(seen, {"live", "changed", "erased"})
        for ident, found in out["states"].items():
            with self.subTest(ident=ident, states=found):
                self.assertIn(ident, out["found"])
                self.assertEqual(len(out["found"][ident]), 1)
        self.assertEqual(out["states"][out["erased"]], ["erased"])

    def test_unknown_id_gets_no_key(self) -> None:
        out = fixture_roots()
        self.assertNotIn(UNKNOWN, out["found"])

    def test_each_key_is_a_stored_id(self) -> None:
        out = fixture_roots()
        self.assertEqual(sorted(out["found"]), out["ids"])


if __name__ == "__main__":
    unittest.main()
