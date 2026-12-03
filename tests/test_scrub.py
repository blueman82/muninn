"""muninn scrub changes one text to [scrubbed] and keeps all other text.

Synthetic Codex rollouts and a temp MUNINN_HOME only. The scrubbed text is
synthetic.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any

from muninn import store, store_text
from tests.cli_support import CliCase
from tests.ingest_support import TID
from tests.learner_run_support import LearnerRunCase, item
from tests.test_classify import user_msg
from tests.test_cli_memory_decisions import DecisionCliCase
from tests.test_tool_output_search import RESULTS, ToolOutputCase, preview

OTHER = "0199dddd-0000-4000-8000-000000000004"
SECRET = "hunter2-" + "x9" * 8
REPLY = f"the token is {SECRET} ok"
SCRUBBED = "the token is [scrubbed] ok"
REF = f"codex:{TID}:3.1"
OTHER_REF = f"codex:{OTHER}:3.1"


def digest(path: Path) -> str:
    """Hash a file to show that it did not change.

    Args:
        path: The file.

    Returns:
        The hex SHA-256 of the file bytes.
    """
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ScrubTests(CliCase):
    """Two sessions share one reply that holds the text."""

    def setUp(self) -> None:
        super().setUp()
        self.conn.close()
        self.first = self.session(TID, "first prompt words", REPLY)
        self.second = self.session(OTHER, "second prompt words", REPLY)
        self.ingest()

    def ingest(self, *argv: str) -> None:
        """Run one ingest pass through the CLI and check its exit code.

        Args:
            *argv: More flags, for example ``--full``.
        """
        code, out, _ = self.muninn("ingest", *argv)
        self.assertEqual(code, 0, out)

    def scrub(self, *argv: str) -> dict[str, Any]:
        """Run ``muninn scrub`` and check its exit code.

        Args:
            *argv: The text and more flags.

        Returns:
            The answer.
        """
        code, out, _ = self.muninn("scrub", *argv)
        self.assertEqual(code, 0, out)
        return out

    def opened(self, ref: str, *argv: str) -> dict[str, Any]:
        """Open one event.

        Args:
            ref: The event REF.
            *argv: More flags, for example ``--raw``.

        Returns:
            The open answer.
        """
        _, out, _ = self.muninn("open", ref, *argv)
        return out

    def hits(self, text: str) -> list[Any]:
        """Search every project.

        Args:
            text: The query.

        Returns:
            The prompt and reply hits.
        """
        _, out, _ = self.muninn("search", text, "--all-projects")
        return out["hits"]

    def test_dry_run_counts_and_changes_nothing(self) -> None:
        out = self.scrub(SECRET)
        self.assertIs(out["dry_run"], True)
        self.assertEqual(out["texts"], 1)
        self.assertEqual(out["events"], 2)
        self.assertGreaterEqual(out["raw_lines"], 1)
        files = {str(self.first), str(self.second)}
        self.assertEqual(set(out["provider_files"]), files)
        self.assertIsInstance(out["aside_files"], list)
        self.assertNotIn(SECRET, json.dumps(out))
        self.assertEqual(self.opened(REF)["text"], REPLY)
        self.assertEqual(len(self.hits(SECRET)), 2)

    def test_yes_changes_only_the_text(self) -> None:
        transcripts = (digest(self.first), digest(self.second))
        out = self.scrub(SECRET, "--yes")
        self.assertIs(out["dry_run"], False)
        self.assertEqual(out["events"], 2)
        self.assertEqual(out["residue"], 0)
        self.assertNotIn(SECRET, json.dumps(out))
        self.assertEqual(self.opened(REF)["text"], SCRUBBED)
        self.assertEqual(self.opened(OTHER_REF)["text"], SCRUBBED)
        raw = self.opened(REF, "--raw")["raw"]
        self.assertNotIn(SECRET, raw)
        self.assertIn("[scrubbed]", raw)
        self.assertEqual(self.hits(SECRET), [])
        self.assertTrue(self.hits("first prompt words"))
        after = (digest(self.first), digest(self.second))
        self.assertEqual(after, transcripts)
        path = store.db_path(self.home)
        with closing(store.connect_ro(path)) as conn:
            rows = conn.execute("SELECT key, text FROM event_text").fetchall()
        for key, text in rows:
            self.assertEqual(key, store_text.text_key(text))
            self.assertNotIn(SECRET, text)

    def test_a_new_read_of_the_same_line_is_scrubbed_again(self) -> None:
        self.scrub(SECRET, "--yes")
        self.ingest("--full")
        self.assertEqual(self.opened(REF)["text"], SCRUBBED)
        self.assertNotIn(SECRET, self.opened(REF, "--raw")["raw"])
        self.assertEqual(self.hits(SECRET), [])
        self.append(self.first, [user_msg(3, f"again {SECRET}")])
        self.ingest()
        self.assertEqual(
            self.opened(f"codex:{TID}:4.1")["text"], f"again {SECRET}"
        )

    def test_rebuild_keeps_the_scrub(self) -> None:
        self.scrub(SECRET, "--yes")
        code, out, _ = self.muninn("rebuild")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.opened(REF)["text"], SCRUBBED)
        self.assertEqual(self.hits(SECRET), [])

    def test_answer_lists_set_aside_store_copies(self) -> None:
        aside = self.home / f"{store.PRE_UPGRADE_PREFIX}0123456789ab"
        aside.write_bytes(b"a frozen copy")
        aside.chmod(0o600)
        out = self.scrub(SECRET)
        self.assertIn(str(aside), out["aside_files"])
        self.assertTrue(out["aside_remove"])

    def test_short_text_is_refused(self) -> None:
        code, out, _ = self.muninn("scrub", "tok", "--yes")
        self.assertEqual(code, 2, out)
        self.assertEqual(self.opened(REF)["text"], REPLY)
        code, out, _ = self.muninn("scrub", "toke")
        self.assertEqual(code, 0, out)
        self.assertIs(out["dry_run"], True)

    def test_call_log_holds_no_text(self) -> None:
        self.scrub(SECRET)
        self.scrub(SECRET, "--yes")
        log = (self.home / "calls.jsonl").read_text()
        self.assertIn("scrub", log)
        self.assertNotIn(SECRET, log)


class SavedFileScrubTests(ToolOutputCase):
    """A scrubbed saved tool-results file stays scrubbed after a re-read."""

    def setUp(self) -> None:
        super().setUp()
        self.saved = self.roots["claude-projects"] / RESULTS
        self.saved.mkdir(parents=True)
        self.file = self.saved / "toolu_9.txt"
        self.file.write_text(f"head line\nthe key is {SECRET} end\ntail\n")
        self.claude_session(preview("toolu_9.txt"))
        self.ingest()

    def event_ref(self) -> str:
        """Return the REF of the tool output event."""
        found = self.search(SECRET)["tool_output_hits"]
        self.assertEqual(len(found), 1)
        return str(found[0]["ref"])

    def test_dry_run_lists_the_saved_file(self) -> None:
        # The raw line holds only the preview, so the file is the source.
        code, out, _ = self.muninn("scrub", SECRET)
        self.assertEqual(code, 0, out)
        self.assertIn(str(self.file), out["provider_files"])
        self.assertNotIn(SECRET, json.dumps(out))

    def test_scrub_then_full_ingest_keeps_the_text_out(self) -> None:
        ref = self.event_ref()
        before = digest(self.file)
        code, out, _ = self.muninn("scrub", SECRET, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["residue"], 0)
        self.ingest()
        code, out, _ = self.muninn("ingest", "--full")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.search(SECRET)["tool_output_hits"], [])
        text = self.full_text(ref)
        self.assertEqual(text, "head line\nthe key is [scrubbed] end\ntail\n")
        self.assertEqual(digest(self.file), before)
        for row in self.rows("SELECT text FROM event_text"):
            self.assertNotIn(SECRET, row[0])
        _, opened, _ = self.muninn("open", ref, "--raw")
        self.assertNotIn(SECRET, json.dumps(opened))

    def test_rebuild_keeps_the_saved_file_scrub(self) -> None:
        self.muninn("scrub", SECRET, "--yes")
        code, out, _ = self.muninn("rebuild")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.search(SECRET)["tool_output_hits"], [])


OWNER = f"plz always keep {SECRET} as the zebra key here"
QUOTE = f"keep {SECRET} as the zebra key"
SENTENCE = f"Keep {SECRET} as the zebra key."
SCRUBBED_SENTENCE = "Keep [scrubbed] as the zebra key."


def text_cells(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
    """Return each text value of each table of the store.

    Args:
        conn: A store connection.

    Returns:
        Tuples of table, column and text.
    """
    found: list[tuple[str, str, str]] = []
    tables = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()
    for (table,) in tables:
        columns = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
        for column in columns:
            name = column[1]
            rows = conn.execute(
                f'SELECT "{name}" FROM "{table}" '
                f"WHERE typeof(\"{name}\")='text'"
            ).fetchall()
            found.extend((table, name, row[0]) for row in rows)
    return found


class KnowledgeScrubTests(LearnerRunCase):
    """Scrub also changes knowledge, learning and decision rows."""

    def setUp(self) -> None:
        super().setUp()
        self.set_plan(items=[item(SENTENCE, 2, QUOTE)])
        self.queue(OWNER, "I will do that.")
        self.drain()
        self.assertEqual(self.sentences(), [SENTENCE])
        self.ident = self.known()[0]["id"]

    def holders(self) -> list[tuple[str, str]]:
        """Return the table and column of each text that holds SECRET."""
        return [
            (table, column)
            for table, column, text in text_cells(self.conn)
            if SECRET in text
        ]

    def failed_checks(self) -> set[str]:
        """Return the names of the doctor checks that fail."""
        _, out, _ = self.muninn("doctor")
        return {
            str(check["check"])
            for check in out["checks"]
            if check["ok"] is False
        }

    def proof(self) -> str:
        """Return the proof answer of the only knowledge, as JSON."""
        code, out, _ = self.muninn("know", "show", "--proof", self.ident)
        self.assertEqual(code, 0, out)
        return json.dumps(out)

    def test_dry_run_counts_knowledge_rows(self) -> None:
        self.assertIn("knowledge_claim", {t for t, _ in self.holders()})
        code, out, _ = self.muninn("scrub", SECRET)
        self.assertEqual(code, 0, out)
        self.assertGreaterEqual(out["knowledge_rows"], 1)
        self.assertNotIn(SECRET, json.dumps(out))
        self.assertEqual(self.sentences(), [SENTENCE])
        self.assertIn(SECRET, self.proof())

    def test_yes_scrubs_each_table(self) -> None:
        code, out, _ = self.muninn("scrub", SECRET, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["residue"], 0)
        self.assertGreaterEqual(out["knowledge_rows"], 1)
        self.assertEqual(self.holders(), [])
        self.assertEqual(self.sentences(), [SCRUBBED_SENTENCE])

    def test_knowledge_search_uses_the_new_text(self) -> None:
        self.muninn("scrub", SECRET, "--yes")
        code, out, _ = self.muninn("know", "search", "hunter2")
        self.assertEqual(code, 0, out)
        self.assertNotIn(SECRET, json.dumps(out))
        self.assertNotIn(self.ident, json.dumps(out))
        code, out, _ = self.muninn("know", "search", "zebra")
        self.assertEqual(code, 0, out)
        self.assertIn(self.ident, json.dumps(out))

    def test_proof_and_doctor_stay_good(self) -> None:
        before = self.failed_checks()
        self.muninn("scrub", SECRET, "--yes")
        proof = self.proof()
        self.assertNotIn(SECRET, proof)
        self.assertIn("[scrubbed]", proof)
        self.assertIn("zebra key here", proof)
        self.assertEqual(self.failed_checks(), before)

    def test_knowledge_stays_active_after_a_full_ingest(self) -> None:
        self.muninn("scrub", SECRET, "--yes")
        code, out, _ = self.muninn("ingest", "--full")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.sentences(), [SCRUBBED_SENTENCE])
        self.assertEqual(self.known()[0]["state"], "active")
        proof = self.proof()
        self.assertNotIn(SECRET, proof)
        self.assertIn("zebra key here", proof)
        self.assertEqual(self.holders(), [])


class CandidateScrubTests(DecisionCliCase):
    """Scrub changes candidates, decisions and review rows."""

    def setUp(self) -> None:
        super().setUp()
        content = f"Keep {SECRET} as the zebra key."
        view = self.stage(self.result([self.note(content=content)]))
        self.ident = view.id
        request = self.context.request_id
        text = json.dumps({"seen": SECRET})
        self.conn.execute(
            "INSERT INTO review_attempt(id,request_id,generation,"
            "observed_json,started_at,progress_at) VALUES(?,?,?,?,?,?)",
            ("A_scrub", request, 1, text, 1.0, 1.0),
        )
        self.conn.execute(
            "INSERT INTO review_call(attempt_id,round_index,"
            "budget_account_id,policy_digest,state,reserved_at,"
            "requested_json,observed_json) VALUES(?,?,?,?,?,?,?,?)",
            ("A_scrub", 1, "b", "d", "reserved", 1.0, text, text),
        )
        self.conn.execute(
            "INSERT INTO unresolved(id,request_id,item_json,affected_json,"
            "support_json,created_at,state) VALUES(?,?,?,?,?,?,?)",
            ("U_scrub", request, text, "[]", "[]", 1.0, "open"),
        )
        self.conn.commit()
        held = self.holders()
        for table in (
            "memory_candidate",
            "review_attempt",
            "review_call",
            "unresolved",
        ):
            self.assertIn(table, held)

    def holders(self) -> set[str]:
        """Return the tables that hold SECRET."""
        return {
            table for table, _, text in text_cells(self.conn) if SECRET in text
        }

    def test_scrub_changes_candidate_and_review_rows(self) -> None:
        code, out = self.call("scrub", SECRET, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["residue"], 0)
        self.assertEqual(self.holders(), set())
        count = self.row("SELECT count(*) FROM memory_candidate")[0]
        self.assertEqual(count, 1)

    def test_candidate_commands_accept_a_scrubbed_candidate(self) -> None:
        self.call("scrub", SECRET, "--yes")
        code, out = self.call("know", "decision", "status", self.ident)
        self.assertEqual(code, 0, out)
        self.assertEqual(out["state"], "waiting_verification")
        code, out = self.call("know", "decision", "show", self.ident)
        self.assertEqual(code, 0, out)
        self.assertNotIn(SECRET, json.dumps(out))
        self.assertIn("[scrubbed]", out["text"])
        code, out = self.call("know", "list")
        self.assertEqual(code, 0, out)
        self.assertNotIn(SECRET, json.dumps(out))

    def test_a_scrubbed_candidate_can_still_get_a_decision(self) -> None:
        self.call("scrub", SECRET, "--yes")
        proof = self.approve(self.intent(self.ident))
        self.assertIsNotNone(proof)
        row = self.row(
            "SELECT state FROM memory_decision WHERE candidate_id=?",
            (self.ident,),
        )
        self.assertEqual(row[0], "verified")
        self.assertEqual(self.holders(), set())

    def test_a_scrubbed_decision_row_holds_no_secret(self) -> None:
        wording = f"Please approve memory {self.ident}. Keep {SECRET}."
        self.approve(self.intent(self.ident, wording=wording))
        code, out = self.call("scrub", SECRET, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.holders(), set())
        count = self.row("SELECT count(*) FROM memory_decision")[0]
        self.assertEqual(count, 1)
        code, out = self.call("know", "decision", "status", self.ident)
        self.assertEqual(code, 0, out)
        self.assertNotIn(SECRET, json.dumps(out))


if __name__ == "__main__":
    unittest.main()
