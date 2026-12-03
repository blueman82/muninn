"""Muninn keeps text whole: no redaction, all lines archived, no leaks.

Synthetic provider trees and a temp MUNINN_HOME only. The tests build
secret-like values at run time.
"""

from __future__ import annotations

import importlib.util
import unittest
from contextlib import closing
from typing import Any
from unittest import mock

from muninn import classify, cli, store
from tests.classify_claude_support import claude_rec, tool_result, tool_use
from tests.classify_support import EXEC_ARGS, SK, fc_output, function_call
from tests.cli_support import CliCase, fake_run
from tests.erase_support import EraseCase
from tests.ingest_support import TID, primary, rollout
from tests.test_classify import codex_meta, user_msg

TOKEN = "hunter2" + "Qz" * 8
PROMPT = f"password={TOKEN} and {SK} here"
OTHER = "0199dddd-0000-4000-8000-000000000004"
SHARED = "please run the shared check again"
CANARY = "CANARYTOOL" + "k7" * 9
RESULTS = "-work-repo/sess-1/tool-results"


class NoRedactionTests(CliCase):
    """Stored text, answers and raw lines keep secret-like values."""

    def setUp(self) -> None:
        super().setUp()
        self.conn.close()

    def test_redaction_module_is_gone(self) -> None:
        self.assertIsNone(importlib.util.find_spec("muninn.redaction"))

    def test_secret_like_text_is_kept_whole(self) -> None:
        self.session(TID, PROMPT, "a reply")
        self.assertEqual(self.muninn("ingest")[0], 0)
        _, out, _ = self.muninn("open", f"codex:{TID}:2.1", "--raw")
        self.assertEqual(out["text"], PROMPT)
        self.assertNotIn("raw_redacted", out)
        self.assertIn(TOKEN, out["raw"])
        self.assertIn(SK, out["raw"])
        _, found, _ = self.muninn("search", TOKEN, "--all-projects")
        self.assertTrue(found["hits"])


class ReReadTests(EraseCase):
    """Muninn reads a source of an older classifier again, in full."""

    def test_old_classifier_source_is_read_again(self) -> None:
        self.assertGreaterEqual(classify.CLASSIFIER_VERSION, 5)
        self.write(rollout(), primary())
        self.run_ingest()
        self.conn.execute(
            "UPDATE source SET classifier_version = ?",
            (classify.CLASSIFIER_VERSION - 1,),
        )
        self.conn.execute("DELETE FROM source_line WHERE line = 2")
        stats = self.run_ingest()
        self.assertGreater(stats.events_removed, 0)
        lines = [
            row[0]
            for row in self.conn.execute(
                "SELECT line FROM source_line ORDER BY line"
            )
        ]
        self.assertEqual(lines, [1, 2, 3])

    def test_erase_event_keeps_a_text_that_another_event_has(self) -> None:
        for tid in (TID, OTHER):
            records = [
                codex_meta("user", tid),
                user_msg(1, "run the shared check"),
                function_call(2, "exec_command", EXEC_ARGS, "c1"),
                fc_output(3, "c1", SHARED),
            ]
            self.write(rollout(tid), records)
        self.run_ingest()
        out = self.erase(event_ref=f"codex:{TID}:4.1")
        self.assertEqual(out["residue"], 0)
        texts = "SELECT count(*) FROM event_text WHERE text = ?"
        self.assertEqual(self.count(texts, SHARED), 1)
        kept = [e[3] for e in self.events(OTHER) if e[3] == SHARED]
        self.assertEqual(kept, [SHARED])
        self.assertNotIn(SHARED, [e[3] for e in self.events(TID)])


class PositionTests(CliCase):
    """Erase and the reports reach each new place that keeps text."""

    def setUp(self) -> None:
        super().setUp()
        self.conn.close()
        folder = self.roots["claude-projects"] / RESULTS
        folder.mkdir(parents=True)
        (folder / "toolu_9.txt").write_text(f"saved {CANARY} output\n")
        preview = (
            "<persisted-output>\n"
            "Output too large (300.0KB). Full output saved to: "
            f"/elsewhere/{RESULTS}/toolu_9.txt\n\n"
            "Preview (first 2KB):\nhead\n...\n</persisted-output>"
        )
        cwd = str(self.repo)
        call = tool_use("Bash", {"command": "cat notes.txt"}, "toolu_9")
        records = [
            claude_rec("user", "read the saved notes", cwd=cwd),
            claude_rec("assistant", [call], cwd=cwd),
            claude_rec("user", [tool_result("toolu_9", preview)], cwd=cwd),
        ]
        self.write("-work-repo/sess-1.jsonl", records, root="claude-projects")
        self.assertEqual(self.muninn("ingest")[0], 0)

    def tool_hits(self) -> list[Any]:
        """Search every project for the canary.

        Returns:
            The tool output hits.
        """
        _, out, _ = self.muninn("search", CANARY, "--all-projects")
        return out["tool_output_hits"]

    def test_erase_match_removes_text_of_a_saved_output_file(self) -> None:
        self.assertEqual(len(self.tool_hits()), 1)
        code, out, _ = self.muninn("erase", "--match", CANARY, "--yes")
        self.assertEqual(code, 0, out)
        self.assertGreaterEqual(out["events"], 1)
        self.assertEqual(out["residue"], 0)
        self.assertEqual(self.tool_hits(), [])
        self.assertEqual(self.muninn("ingest", "--full")[0], 0)
        self.assertEqual(self.tool_hits(), [])

    def test_logs_and_reports_hold_no_transcript_text(self) -> None:
        ref = self.tool_hits()[0]["ref"]
        self.muninn("open", ref)
        self.muninn("scrub", CANARY)
        self.muninn("tool-output", "status")
        _, stats, _ = self.muninn("stats")
        with mock.patch.object(cli.obs, "run", fake_run()):
            _, doctor, _ = self.muninn("doctor")
        self.assertNotIn(CANARY, str(stats))
        self.assertNotIn(CANARY, str(doctor))
        for path in self.home.rglob("*"):
            if not path.is_file() or path.name.startswith("muninn.sqlite"):
                continue
            with self.subTest(path=path.name):
                self.assertNotIn(CANARY.encode(), path.read_bytes())
        with closing(store.connect_ro(store.db_path(self.home))) as conn:
            kept = conn.execute(
                "SELECT count(*) FROM event WHERE instr(text, ?) > 0",
                (CANARY,),
            ).fetchone()[0]
        self.assertEqual(kept, 1)


if __name__ == "__main__":
    unittest.main()
