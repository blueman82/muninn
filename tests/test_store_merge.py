"""A merge adds the store of a different person and names each origin.

Synthetic Codex rollouts, temp homes and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import json
import shutil
import unittest
from unittest import mock

from muninn import cli_core, store
from tests.classify_support import codex_meta, reply, user_msg
from tests.ingest_support import rollout
from tests.store_merge_support import (
    MINE_WORD,
    MergeCase,
    fix_manifest,
    journal,
    merge_tables,
    store_id,
)
from tests.store_move_support import (
    GIT_NAME,
    KEEP,
    LATER,
    LATER_WORD,
    REF,
    TOOL_WORD,
    WORD,
    rows,
    sha,
)

ADDED = (
    "sources",
    "events",
    "raw_lines",
    "knowledge",
    "tombstones",
    "scrub_records",
)


class MergeTests(MergeCase):
    """The merge keeps both sides, and each item names its origin."""

    def test_merge_adds_the_other_store_and_keeps_mine(self) -> None:
        exported = self.export()
        self.colleague()
        mine = self.hits(MINE_WORD)
        self.assertTrue(mine)
        self.assertEqual({hit["origin"] for hit in mine}, {"local"})
        before = merge_tables(self.home)
        out = self.merge()
        origin = self.origin()
        self.assertEqual(out["origin"], origin)
        self.assertNotEqual(origin, "local")
        events = exported["counts"]["events"]
        after = merge_tables(self.home)
        self.assertEqual(after["event_row"], before["event_row"] + events)
        self.assertEqual(out["added"]["events"], events)
        self.assertEqual(self.hits(MINE_WORD), mine)
        theirs = self.hits(WORD, "--all-projects")
        self.assertTrue(theirs)
        for hit in theirs:
            self.assertEqual(hit["origin"], origin)
            self.assertEqual(hit["origin_label"], out["label"])
        found = self.ok("search", TOOL_WORD, "--all-projects")
        tools = found["tool_output_hits"]
        self.assertTrue(tools)
        self.assertEqual({hit["origin"] for hit in tools}, {origin})

    def test_merge_answer_has_counts(self) -> None:
        out = self.merged()
        self.assertLessEqual(set(ADDED), set(out["added"]))
        for key in ADDED:
            self.assertIsInstance(out["added"][key], int, key)
        self.assertGreater(out["added"]["sources"], 0)
        self.assertGreater(out["added"]["tombstones"], 0)
        self.assertGreater(out["added"]["scrub_records"], 0)
        self.assertEqual(out["removed"]["events"], 0)
        self.assertLessEqual({"mapped", "new"}, set(out["scopes"]))
        self.assertIn("muninn.sqlite", out["files"])
        total = rows(self.home, "SELECT count(*) FROM event_row")[0][0]
        self.assertEqual(out["counts"]["events"], total)

    def test_open_and_sessions_name_the_origin(self) -> None:
        self.merged()
        origin = self.origin()
        ref = f"{REF}@{origin}"
        refs = [hit["ref"] for hit in self.hits(WORD, "--all-projects")]
        self.assertIn(ref, refs)
        opened = self.ok("open", ref)
        self.assertEqual(opened["text"], f"the notes name {WORD}")
        self.assertEqual(opened["origin"], origin)
        raw = self.ok("open", ref, "--raw")
        self.assertIn(WORD, str(raw["raw"]))
        code, _, _ = self.muninn("open", REF)
        self.assertNotEqual(code, 0)
        listed = self.ok("sessions", "--all-projects")["sessions"]
        found = {item["session"]: item for item in listed}
        theirs = found[f"{KEEP}@{origin}"]
        self.assertEqual(theirs["origin"], origin)
        self.assertEqual(theirs["status"], "missing")
        local = [item for item in listed if item["origin"] == "local"]
        self.assertTrue(local)
        one = self.ok("session", f"{KEEP}@{origin}")
        self.assertIn(WORD, json.dumps(one))

    def test_the_same_thread_id_stays_on_each_side(self) -> None:
        self.export()
        self.computer_b()
        records = [
            codex_meta("user", KEEP, cwd=str(self.repo)),
            user_msg(1, f"my copy {MINE_WORD}"),
            reply(2, "my copy reply"),
        ]
        self.write(rollout(KEEP), records)
        self.ok("ingest")
        out = self.merge()
        prompt = f"codex:{KEEP}:2.1"
        mine = self.ok("open", prompt)
        self.assertEqual(mine["text"], f"my copy {MINE_WORD}")
        self.assertEqual(mine["origin"], "local")
        theirs = self.ok("open", f"{prompt}@{out['origin']}")
        self.assertNotIn(MINE_WORD, theirs["text"])
        self.assertEqual(theirs["origin"], out["origin"])
        found = rows(
            self.home, f"SELECT count(*) FROM source WHERE thread_id='{KEEP}'"
        )
        self.assertEqual(found, [(2,)])

    def test_a_shared_text_is_stored_once(self) -> None:
        self.export()
        self.colleague()
        shared = f"the notes name {WORD}"
        tid = "0199dddd-0000-4000-8000-000000000002"
        records = [
            codex_meta("user", tid, cwd=str(self.repo)),
            user_msg(1, "same words again"),
            reply(2, shared),
        ]
        self.write(rollout(tid), records)
        self.ok("ingest")
        self.merge()
        where = f" WHERE text='{shared}'"
        texts = rows(self.home, "SELECT count(*) FROM event_text" + where)
        self.assertEqual(texts, [(1,)])
        uses = rows(
            self.home,
            "SELECT count(*) FROM event_row e JOIN event_text t"
            f" ON t.id = e.text_id WHERE t.text='{shared}'",
        )
        self.assertEqual(uses, [(2,)])

    def test_a_second_merge_adds_nothing(self) -> None:
        self.merged()
        before = merge_tables(self.home)
        kept = journal(self.home)
        again = self.merge()
        self.assertEqual(again["origin"], self.origin())
        self.assertEqual({again["added"][key] for key in ADDED}, {0})
        self.assertEqual(again["removed"]["events"], 0)
        self.assertEqual(merge_tables(self.home), before)
        self.assertEqual(journal(self.home), kept)

    def test_a_newer_export_adds_only_new_data(self) -> None:
        first = self.export()["counts"]["events"]
        self.colleague()
        self.merge()
        self.computer_a()
        later = [
            codex_meta("user", LATER, cwd=str(self.repo)),
            user_msg(1, f"later {LATER_WORD}"),
            reply(2, "done later"),
        ]
        self.write(rollout(LATER), later)
        self.ok("ingest")
        newer = self.tmp / "newer"
        second = self.ok("export", "--to", str(newer))["counts"]["events"]
        self.assertGreater(second, first)
        self.assertEqual(self.origin(newer), self.origin())
        self.colleague_again()
        out = self.merge(bundle=newer)
        self.assertEqual(out["origin"], self.origin())
        self.assertEqual(out["added"]["events"], second - first)
        self.assertEqual(self.origins_of(LATER_WORD), {out["origin"]})

    def test_export_names_the_store(self) -> None:
        self.export()
        manifest = json.loads((self.bundle / "manifest.json").read_text())
        self.assertRegex(manifest["store_id"], "^[0-9a-f]{32}$")
        self.assertEqual(manifest["label"], GIT_NAME)
        again = self.tmp / "again"
        self.ok("export", "--to", str(again))
        self.assertEqual(store_id(again), store_id(self.bundle))
        self.fresh_install()
        self.ok("import", str(self.bundle))
        moved = self.tmp / "moved"
        self.ok("export", "--to", str(moved))
        self.assertEqual(store_id(moved), store_id(self.bundle))

    def test_the_label_of_an_origin(self) -> None:
        self.ok("export", "--to", str(self.bundle), "--label", "Ana")
        self.colleague()
        out = self.merge()
        self.assertEqual(out["label"], "Ana")
        hits = self.hits(WORD, "--all-projects")
        self.assertEqual({hit["origin_label"] for hit in hits}, {"Ana"})
        out = self.merge("--label", "Team")
        self.assertEqual(out["label"], "Team")
        hits = self.hits(WORD, "--all-projects")
        self.assertEqual({hit["origin_label"] for hit in hits}, {"Team"})

    def test_origins_lists_each_origin(self) -> None:
        out = self.merged()
        origin = out["origin"]
        found = self.ok("origins")["origins"]
        listed = {item["origin"]: item for item in found}
        self.assertEqual(set(listed), {"local", origin})
        self.assertEqual(listed["local"]["label"], "local")
        self.assertEqual(listed[origin]["label"], out["label"])
        self.assertEqual(listed[origin]["events"], out["added"]["events"])
        total = rows(self.home, "SELECT count(*) FROM event_row")[0][0]
        events = sum(item["events"] for item in listed.values())
        self.assertEqual(events, total)

    def test_search_can_keep_one_origin(self) -> None:
        origin = self.merged()["origin"]
        everywhere = "--all-projects"
        self.assertTrue(self.hits(WORD, everywhere, "--origin", origin))
        self.assertEqual(self.hits(WORD, everywhere, "--origin", "local"), [])
        self.assertTrue(self.hits(MINE_WORD, everywhere, "--origin", "local"))
        theirs = self.hits(MINE_WORD, everywhere, "--origin", origin)
        self.assertEqual(theirs, [])

    def test_own_bundle_is_refused(self) -> None:
        self.export()
        before = sha(store.db_path(self.home))
        code, out, _ = self.muninn("import", str(self.bundle), "--merge")
        self.assertEqual((code, out["error"]), (2, "bundle_is_local"))
        self.assertEqual(sha(store.db_path(self.home)), before)

    def test_merge_into_a_fresh_store(self) -> None:
        self.export()
        self.fresh_install()
        out = self.merge()
        self.assertEqual(self.origins_of(WORD), {out["origin"]})

    def test_a_bad_bundle_changes_nothing(self) -> None:
        self.export()
        changed = self.tmp / "changed"
        shutil.copytree(self.bundle, changed)
        with (changed / "muninn.sqlite").open("ab") as handle:
            handle.write(b"x")
        broken = self.tmp / "broken"
        shutil.copytree(self.bundle, broken)
        (broken / "muninn.sqlite").write_bytes(b"not a store" * 100)
        fix_manifest(broken)
        self.colleague()
        for folder in (changed, broken):
            names = {p.name for p in self.home.iterdir()} - {"calls.jsonl"}
            before = sha(store.db_path(self.home))
            kept = journal(self.home)
            code, out, _ = self.muninn("import", str(folder), "--merge")
            self.assertEqual((code, out["error"]), (2, "bundle_invalid"))
            self.assertEqual(sha(store.db_path(self.home)), before)
            self.assertEqual(journal(self.home), kept)
            after = {p.name for p in self.home.iterdir()} - {"calls.jsonl"}
            self.assertEqual(after, names)

    def test_merge_waits_for_the_writer(self) -> None:
        self.export()
        self.colleague()
        before = merge_tables(self.home)
        with (
            store.writer_lock(self.home, wait_s=0),
            mock.patch.object(cli_core, "WRITER_WAIT_S", 0),
        ):
            code, out, _ = self.muninn("import", str(self.bundle), "--merge")
        self.assertEqual((code, out["error"]), (3, "busy"))
        self.assertEqual(merge_tables(self.home), before)

    def test_merge_keeps_the_local_settings(self) -> None:
        self.ok("tool-output", "off")
        self.ok("learn", "on")
        self.export()
        self.colleague()
        self.merge()
        status = self.ok("tool-output", "status")
        self.assertEqual(status["tool_output"], "on")
        self.assertFalse((self.home / "tool-output.off").exists())
        self.assertFalse((self.home / "learning.json").exists())

    def test_answer_and_log_hold_no_text(self) -> None:
        label = "Quokkalabel"
        self.ok("export", "--to", str(self.bundle), "--label", label)
        self.colleague()
        out = self.merge()
        text = json.dumps(out)
        for word in (WORD, TOOL_WORD, MINE_WORD):
            self.assertNotIn(word, text)
        log = (self.home / "calls.jsonl").read_text()
        self.assertTrue(log)
        for word in (WORD, TOOL_WORD, MINE_WORD, label):
            self.assertNotIn(word, log)

    def test_plain_import_still_refuses_a_store(self) -> None:
        self.merged()
        before = sha(store.db_path(self.home))
        code, out, _ = self.muninn("import", str(self.bundle))
        self.assertEqual((code, out["error"]), (2, "store_exists"))
        self.assertEqual(sha(store.db_path(self.home)), before)


if __name__ == "__main__":
    unittest.main()
