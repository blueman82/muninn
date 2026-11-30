"""Protect nested governed text without changing protocol identifiers."""

from __future__ import annotations

import contextlib
import io
import json
import os
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from muninn import cli, review_requests
from muninn.cli_output import redacted
from tests.cli_support import CANARY, CliCase
from tests.hook_support import HookCliCase
from tests.test_classify import SK
from tests.test_ingest import TID

SECRET = "AKIA" + "ABCDEFGHIJKLMNOP"
OTHER = "0199aaaa-bbbb-4ccc-8ddd-ffffffffffff"
SESSION_VARS = (
    "CLAUDE_CODE_SESSION_ID",
    "CODEX_SESSION_ID",
    "CODEX_THREAD_ID",
)


def squash(text: str) -> str:
    """Drop whitespace and highlight marks so wrapped text compares.

    Args:
        text: Output or snippet text.

    Returns:
        The text with no whitespace and no ``«`` or ``»``.
    """
    return "".join(text.split()).replace("«", "").replace("»", "")


class Tty(io.StringIO):
    """A captured stdout that says it is a terminal."""

    def isatty(self) -> bool:
        """Report a terminal.

        Returns:
            Always True.
        """
        return True


class TypedOutputTests(unittest.TestCase):
    """Exercise final JSON shaping for current typed content fields."""

    def test_nested_content_lists_and_nullable_text_are_redacted(self) -> None:
        fields = (
            "content",
            "title",
            "reason",
            "conditions",
            "question",
            "excerpt",
            "condition",
            "claim",
            "no_change_reason",
            "retracted_reason",
            "text",
            "quote",
            "preview",
            "first_prompt",
            "retract_reason",
        )
        value: dict[str, Any] = {
            "knowledge": [{"body": dict.fromkeys(fields, SECRET)}],
            "receipt": {"no_change_reason": None},
            "proposal": {"conditions": [SECRET, "ordinary condition"]},
            "detail": {"evidence": [{"excerpt": SECRET}]},
        }
        answer = redacted(value)
        self.assertNotIn(SECRET, json.dumps(answer))
        self.assertEqual(value["detail"]["evidence"][0]["excerpt"], SECRET)
        self.assertEqual(answer["receipt"]["no_change_reason"], None)
        self.assertEqual(
            answer["proposal"]["conditions"],
            ["[redacted:secret]", "ordinary condition"],
        )
        for key in fields:
            self.assertEqual(
                answer["knowledge"][0]["body"][key], "[redacted:secret]"
            )

    def test_identifiers_codes_matchmarks_and_raw_shape_survive(self) -> None:
        value = {
            "id": SECRET,
            "digest": SECRET,
            "state": "active",
            "error": "review_policy_required",
            "schema_version": 1,
            "snippet": "ordinary «match»",
            "raw": SECRET,
            "evidence": [{"id": "E_" + "a" * 32}],
        }
        answer = redacted(value)
        self.assertEqual(
            answer,
            {k: v for k, v in value.items() if k != "raw"}
            | {"raw_redacted": True},
        )
        self.assertEqual(redacted({"raw": "plain"}), {"raw": "plain"})
        split = SECRET[:8] + "«" + SECRET[8:12] + "»" + SECRET[12:]
        self.assertEqual(
            redacted({"snippet": split}), {"snippet": "[redacted:secret]"}
        )


class TypedCommandOutputTests(HookCliCase):
    """Verify the CLI applies redaction to actual typed producer outputs."""

    def test_knowledge_context_proposal_detail_receipt_and_retraction(
        self,
    ) -> None:
        self.transaction(
            lambda: review_requests.cancel_request(
                self.conn, self.context.request_id, 13.0
            )
        )
        self.context = self.start()
        note = self.add(
            content=f"Searchable zebra {SECRET}",
            conditions=[SECRET],
            reason=SECRET,
        )
        claim = {"text": SECRET, "evidence_refs": [self.evidence[0].id]}
        guide = self.add(
            form="guide",
            kind="procedure",
            title=SECRET,
            summary=claim,
            applicability=[claim],
            steps=[{"key": "first", "claim": claim, "depends_on": []}],
            decision_points=[claim],
            pitfalls=[claim],
            reason=SECRET,
        )
        for arguments in (
            ("know", "list"),
            ("know", "show", note),
            ("know", "show", guide),
            ("know", "context"),
            ("know", "search", "zebra"),
        ):
            code, out, err = self.muninn(*arguments)
            self.assertEqual((code, err), (0, ""), out)
            self.assertNotIn(SECRET, json.dumps(out))
            self.assertIn("[redacted:secret]", json.dumps(out))
            self.assertIn(
                note if guide not in arguments else guide, json.dumps(out)
            )
        code, hidden, err = self.muninn("know", "search", SECRET)
        self.assertEqual((code, err, hidden["knowledge"]), (0, "", []))
        proposal = self.tmp / "proposal.json"
        proposal.write_text(
            json.dumps(
                {
                    "request_id": self.context.request_id,
                    "result": self.result([])
                    .model_copy(update={"no_change_reason": SECRET})
                    .model_dump(mode="json"),
                }
            )
        )
        code, receipt, err = self.muninn(
            "know", "propose", "--input", str(proposal)
        )
        self.assertEqual((code, err), (0, ""), receipt)
        self.assertEqual(receipt["no_change_reason"], "[redacted:secret]")
        self.assertEqual(receipt["request_id"], self.context.request_id)
        self.conn.execute("UPDATE review_evidence SET excerpt=?", (SECRET,))
        code, detail, _ = self.muninn("learn", "show", self.context.request_id)
        self.assertEqual(code, 0, detail)
        self.assertNotIn(SECRET, json.dumps(detail))
        self.assertTrue(detail["evidence"])
        self.assertTrue(
            all(
                row["excerpt"] == "[redacted:secret]"
                for row in detail["evidence"]
            )
        )
        self.assertEqual(
            detail["receipt"]["no_change_reason"], "[redacted:secret]"
        )
        code, withdrawn, _ = self.muninn(
            "know",
            "retract",
            note,
            "--expected-revision",
            "1",
            "--reason",
            SECRET,
        )
        self.assertEqual(code, 0, withdrawn)
        self.assertEqual(withdrawn["retracted_reason"], "[redacted:secret]")
        self.assertNotIn(SECRET, json.dumps(withdrawn))


class SearchTextTests(CliCase):
    """A person at a terminal reads search as text; others get JSON."""

    def setUp(self) -> None:
        super().setUp()
        words = " ".join(f"word{n}" for n in range(40))
        self.session(
            TID, f"where is the {CANARY} config {words}", f"{CANARY} is here"
        )
        self.session(OTHER, f"a second {CANARY} note", "fine")
        self.run_ingest()

    def run_cli(
        self, *argv: str, tty: bool = True, env: dict[str, str] | None = None
    ) -> tuple[int, str]:
        """Run one ``muninn`` call with a terminal or a pipe as stdout.

        Args:
            *argv: Command line after ``muninn``.
            tty: Whether stdout says it is a terminal.
            env: Variables layered over the isolated test environment.

        Returns:
            Exit code and the raw stdout text.
        """
        out = Tty() if tty else io.StringIO()
        err, cwd = io.StringIO(), Path.cwd()
        patch = mock.patch.dict(os.environ, self.env | (env or {}), clear=True)
        with (
            patch,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            os.chdir(self.repo)
            try:
                code = cli.main(list(argv))
            finally:
                os.chdir(cwd)
        return code, out.getvalue()

    def assert_compact(self, text: str) -> Any:
        """Check that text is one compact JSON line, as today.

        Args:
            text: Raw stdout.

        Returns:
            The parsed JSON answer.
        """
        parsed = json.loads(text)
        self.assertEqual(text, json.dumps(parsed, sort_keys=True) + "\n")
        return parsed

    def assert_not_json(self, text: str) -> None:
        """Check that text is not a JSON document.

        Args:
            text: Raw stdout.
        """
        with self.assertRaises(ValueError):
            json.loads(text)

    def test_person_at_terminal_reads_each_hit(self) -> None:
        code_j, piped = self.run_cli("search", CANARY, tty=False)
        hits = self.assert_compact(piped)["hits"]
        self.assertGreaterEqual(len(hits), 2)
        code, text = self.run_cli("search", CANARY)
        self.assertEqual(code, code_j)
        self.assertEqual(code, 0)
        self.assert_not_json(text)
        for hit in hits:
            self.assertIn(hit["ref"], text)
            self.assertIn(hit["ts"][:10], text)
            self.assertIn(hit["provider"], text)
            self.assertIn(hit["kind"], text)
            self.assertIn(squash(hit["snippet"]), squash(text))
        self.assertTrue(text.strip())
        for line in text.splitlines():
            self.assertLessEqual(len(line), 79, line)

    def test_more_pages_give_the_next_page_command(self) -> None:
        _, piped = self.run_cli("search", CANARY, "--limit", "1", tty=False)
        self.assertIs(self.assert_compact(piped)["has_more"], True)
        code, text = self.run_cli("search", CANARY, "--limit", "1")
        self.assertEqual(code, 0)
        self.assert_not_json(text)
        self.assertIn("--page 2", text)
        _, piped = self.run_cli(
            "search", CANARY, "--limit", "1", "--page", "2", tty=False
        )
        _, second = self.run_cli(
            "search", CANARY, "--limit", "1", "--page", "2"
        )
        if self.assert_compact(piped)["has_more"]:
            self.assertIn("--page 3", second)
        else:
            self.assertNotIn("--page 3", second)

    def test_ai_session_keeps_compact_json(self) -> None:
        _, piped = self.run_cli("search", CANARY, tty=False)
        hits = self.assert_compact(piped)["hits"]
        for name in SESSION_VARS:
            with self.subTest(name=name):
                env = {name: "f00dfeed-0000-4000-8000-000000000001"}
                code, text = self.run_cli("search", CANARY, env=env)
                self.assertEqual(code, 0)
                self.assertEqual(self.assert_compact(text)["hits"], hits)

    def test_pipe_keeps_compact_json(self) -> None:
        code, text = self.run_cli("search", CANARY, tty=False)
        self.assertEqual(code, 0)
        self.assertTrue(self.assert_compact(text)["hits"])

    def test_pretty_keeps_indented_json_in_a_terminal(self) -> None:
        for argv, env in (
            (("search", CANARY, "--pretty"), {}),
            (("search", CANARY), {"MUNINN_PRETTY": "1"}),
        ):
            with self.subTest(argv=argv, env=env):
                code, text = self.run_cli(*argv, env=env)
                self.assertEqual(code, 0)
                parsed = json.loads(text)
                self.assertTrue(parsed["hits"])
                self.assertEqual(
                    text, json.dumps(parsed, sort_keys=True, indent=2) + "\n"
                )

    def test_empty_result_is_one_plain_line(self) -> None:
        code_j, piped = self.run_cli("search", "zzqxnothing", tty=False)
        self.assertEqual(self.assert_compact(piped)["hits"], [])
        code, text = self.run_cli("search", "zzqxnothing")
        self.assertEqual(code, code_j)
        self.assert_not_json(text)
        lines = [line for line in text.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, text)

    def test_bare_answers_do_not_crash_the_text(self) -> None:
        answer = {"hits": [], "knowledge": [{"id": "K1"}]}
        with mock.patch("muninn.cli_read.read_store", return_value=answer):
            code, text = self.run_cli("search", "alphaterm betaterm")
        self.assertEqual(code, 0)
        self.assert_not_json(text)
        self.assertIn("K1", text)
        bare: dict[str, object] = {}
        with mock.patch("muninn.cli_read.read_store", return_value=bare):
            code, text = self.run_cli("search", "alphaterm betaterm")
        self.assertEqual(code, 0)
        self.assert_not_json(text)
        lines = [line for line in text.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, text)

    def test_text_is_redacted_and_has_no_control_characters(self) -> None:
        self.conn.execute(
            "INSERT INTO event(source_id, line, part, byte_offset,"
            " line_sha256, seq, role, kind, scope_id, text) SELECT"
            " source_id, 99, 1, 0, 'h', 99, 'user', 'prompt', scope_id, ?"
            " FROM event LIMIT 1",
            (f"{CANARY} \x1b[31mred token={SK}",),
        )
        code, text = self.run_cli("search", CANARY, "--limit", "30")
        self.assertEqual(code, 0)
        self.assert_not_json(text)
        self.assertNotIn(SK, text)
        self.assertNotIn("\x1b", text)

    def test_other_commands_keep_json_in_a_terminal(self) -> None:
        for argv in (("sessions",), ("open", f"codex:{TID}:2.1")):
            with self.subTest(argv=argv[0]):
                code, text = self.run_cli(*argv)
                self.assertEqual(code, 0, text)
                self.assert_compact(text)

    def test_errors_keep_json_in_a_terminal(self) -> None:
        empty = {"MUNINN_HOME": str(self.tmp / "empty")}
        code, text = self.run_cli("search", "x", env=empty)
        self.assertEqual(code, 4)
        self.assertEqual(
            self.assert_compact(text)["error"], "store_unavailable"
        )
        code, text = self.run_cli("search", CANARY, "--since", "garbage")
        code_j, piped = self.run_cli(
            "search", CANARY, "--since", "garbage", tty=False
        )
        wanted = self.assert_compact(piped)["error"]
        self.assertEqual(self.assert_compact(text)["error"], wanted)
        self.assertEqual((code, code_j), (2, 2))
        code, text = self.run_cli("search")
        self.assertEqual((code, text), (2, ""))

    def test_text_output_still_logs_the_call(self) -> None:
        code, _ = self.run_cli("search", CANARY)
        self.assertEqual(code, 0)
        blob = (self.home / "calls.jsonl").read_text()
        self.assertNotIn(CANARY, blob)
        last = json.loads(blob.splitlines()[-1])
        self.assertEqual((last["cmd"], last["exit"]), ("search", 0))
        self.assertEqual(last["actor"], "user")
