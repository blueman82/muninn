"""A store moves to a computer with a new home and no transcripts.

Synthetic Codex rollouts, temp homes and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import json
import sqlite3
import unittest
from contextlib import closing
from unittest import mock

from muninn import cli, store
from tests.classify_support import codex_meta, reply, user_msg
from tests.cli_support import fake_run
from tests.ingest_support import rollout
from tests.store_move_support import (
    GONE,
    GONE_WORD,
    KEEP,
    LATER,
    LATER_WORD,
    REF,
    TOOL_WORD,
    WORD,
    MoveCase,
    rows,
    sha,
    table_counts,
)

STORE_CHECKS = (
    "data_dir_mode",
    "file_modes",
    "unexpected_files",
    "unowned_journal",
    "store_readable",
    "quick_check",
)


class MoveTests(MoveCase):
    """Each kind of data moves and stays usable on computer B."""

    def test_import_keeps_every_row(self) -> None:
        before = table_counts(self.home)
        counts = self.export()["counts"]
        self.assertGreater(counts["tombstones"], 0)
        self.assertGreater(counts["scrub_records"], 0)
        self.assertGreater(counts["tool_output"], 0)
        self.assertEqual(counts["events"], before["event_row"])
        self.assertEqual(counts["raw_lines"], before["raw_line"])
        self.assertEqual(counts["tombstones"], before["tombstone"])
        self.assertEqual(counts["scrub_records"], before["scrub_record"])
        self.computer_b()
        imported = self.ok("import", str(self.bundle))
        self.assertEqual(imported["counts"], counts)
        self.assertGreaterEqual(imported["aliases"], 1)
        after = table_counts(self.home)
        paths = before.pop("scope_path")
        self.assertEqual(after.pop("scope_path"), paths + imported["aliases"])
        self.assertEqual(after, before)

    def test_erase_records_move_and_still_block(self) -> None:
        self.moved()
        journal = "tombstones.jsonl"
        self.assertEqual(sha(self.home / journal), sha(self.home_a / journal))
        rel = rollout(GONE)
        target = self.roots["codex-sessions"] / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        source = self.roots_a["codex-sessions"] / rel
        target.write_bytes(source.read_bytes())
        self.ok("ingest")
        self.assertEqual(self.hits(GONE_WORD, "--all-projects"), [])
        self.assertTrue(self.hits(WORD, "--all-projects"))

    def test_search_and_open_without_transcripts(self) -> None:
        self.moved()
        self.ok("ingest")
        found = rows(self.home, "SELECT status FROM source")
        self.assertEqual({row[0] for row in found}, {"missing"})
        self.assertIn(REF, [hit["ref"] for hit in self.hits(WORD)])
        opened = self.ok("open", REF)
        self.assertEqual(opened["text"], f"the notes name {WORD}")
        raw = self.ok("open", REF, "--raw")
        self.assertIn(WORD, str(raw["raw"]))
        tools = self.ok("search", TOOL_WORD)["tool_output_hits"]
        self.assertTrue(tools)
        text = self.ok("open", tools[0]["ref"])["text"]
        self.assertIn(TOOL_WORD, text)

    def test_new_events_and_subfolders_use_the_old_scope(self) -> None:
        self.moved()
        later = [
            codex_meta("user", LATER, cwd=str(self.repo)),
            user_msg(1, f"later {LATER_WORD}"),
            reply(2, "done"),
        ]
        self.write(rollout(LATER), later)
        self.ok("ingest")
        self.repo = self.repo / "sub"
        self.repo.mkdir()
        old, new = self.hits(WORD), self.hits(LATER_WORD)
        self.assertTrue(old)
        self.assertTrue(new)
        self.assertEqual(len({hit["scope"] for hit in old + new}), 1)

    def test_erase_works_after_the_move(self) -> None:
        self.moved()
        self.ok("ingest")
        self.assertTrue(self.hits(WORD))
        self.ok("erase", "--match", WORD)
        self.assertTrue(self.hits(WORD))
        self.ok("erase", "--match", WORD, "--yes")
        self.assertEqual(self.hits(WORD, "--all-projects"), [])

    def test_doctor_accepts_the_imported_home(self) -> None:
        self.moved()
        with mock.patch.object(cli.obs, "run", fake_run()):
            _, out, _ = self.muninn("doctor")
        checks = {check["check"]: check["ok"] for check in out["checks"]}
        for name in STORE_CHECKS:
            self.assertIs(checks[name], True, name)

    def test_settings_move(self) -> None:
        self.ok("tool-output", "off")
        self.ok("learn", "on")
        self.moved()
        status = self.ok("tool-output", "status")
        self.assertEqual(status["tool_output"], "off")
        name = "learning.json"
        self.assertEqual(sha(self.home / name), sha(self.home_a / name))

    def test_bundle_settings_replace_the_new_settings(self) -> None:
        self.ok("learn", "on")
        self.export()
        self.fresh_install()
        self.ok("tool-output", "off")
        imported = self.ok("import", str(self.bundle))
        self.assertNotIn("tool-output.off", imported["files"])
        self.assertFalse((self.home / "tool-output.off").exists())
        status = self.ok("tool-output", "status")
        self.assertEqual(status["tool_output"], "on")
        self.assertTrue((self.home / "learning.json").exists())

    def test_sessions_find_the_old_project(self) -> None:
        self.moved()
        self.ok("ingest")
        out = self.ok("sessions")
        self.assertIn(KEEP, json.dumps(out))

    def test_scrub_works_after_the_move(self) -> None:
        self.moved()
        self.ok("ingest")
        self.assertTrue(self.ok("search", TOOL_WORD)["tool_output_hits"])
        self.ok("scrub", TOOL_WORD, "--yes")
        found = self.ok("search", TOOL_WORD, "--all-projects")
        self.assertEqual(found["tool_output_hits"], [])
        self.assertEqual(found["hits"], [])

    def test_a_known_folder_keeps_its_scope(self) -> None:
        taken = str(self.tmp / "B-user" / "proj")
        with closing(sqlite3.connect(store.db_path(self.home))) as conn:
            conn.execute(
                "INSERT INTO scope(key, label, kind)"
                " VALUES('/elsewhere', 'elsewhere', 'dir')"
            )
            conn.execute(
                "INSERT INTO scope_path(cwd, scope_id, method)"
                " SELECT ?, id, 'cwd' FROM scope"
                " WHERE key = '/elsewhere'",
                (taken,),
            )
            conn.commit()
        self.moved()
        self.assertEqual(str(self.repo), taken)
        found = rows(
            self.home,
            "SELECT s.key FROM scope_path p"
            " JOIN scope s ON s.id = p.scope_id"
            f" WHERE p.cwd = '{taken}'",
        )
        self.assertEqual(found, [("/elsewhere",)])
        self.assertEqual(self.hits(WORD), [])

    def test_answers_and_logs_hold_no_text(self) -> None:
        exported = self.export()
        self.computer_b()
        imported = self.ok("import", str(self.bundle))
        for word in (WORD, TOOL_WORD):
            self.assertNotIn(word, json.dumps(exported))
            self.assertNotIn(word, json.dumps(imported))
            for home in (self.home_a, self.home):
                log = home / "calls.jsonl"
                if log.exists():
                    self.assertNotIn(word, log.read_text())


if __name__ == "__main__":
    unittest.main()
