"""A wrong --kind or --origin value names the correct values."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any

from muninn.query.constants import ALL_KINDS
from tests.query_support import QueryCase

PEER = "0123456789abcdef"
TWINS = ("aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb")
READERS = (
    ("search", "zebra", "--all-projects"),
    ("know", "list"),
    ("know", "search", "zebra"),
)


class FlagValueTests(QueryCase):
    """The CLI refuses a wrong flag value and lists the correct ones."""

    repo: int

    def setUp(self) -> None:
        super().setUp()
        self.repo = self.add_scope("/repo")
        self.add_event(self.add_source("t1"), self.repo, "zebra prompt")
        self.add_origin(PEER, "peer")

    def add_origin(self, ident: str, label: str) -> None:
        """Add one origin row and commit it for the CLI.

        Args:
            ident: The origin id.
            label: The origin label.
        """
        self.rw.execute(
            "INSERT INTO origin(id, label, store_id) VALUES (?, ?, NULL)",
            (ident, label),
        )
        self.rw.commit()

    def run_cli(self, *argv: str) -> subprocess.CompletedProcess[str]:
        """Run ``muninn`` in a child process on the temp store.

        Args:
            *argv: The command line after ``muninn``.

        Returns:
            The finished process with text output.
        """
        keep = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("MUNINN_", "CLAUDE_CODE_SESSION", "CODEX_"))
        }
        env = keep | {
            "MUNINN_HOME": str(self.home),
            "PYTHONDONTWRITEBYTECODE": "1",
            "COLUMNS": "200",
        }
        return subprocess.run(
            [sys.executable, "-m", "muninn", *argv],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def answer(self, *argv: str) -> tuple[int, dict[str, Any]]:
        """Run ``muninn`` and parse its JSON answer.

        Args:
            *argv: The command line after ``muninn``.

        Returns:
            The exit code and the parsed answer.
        """
        done = self.run_cli(*argv)
        return done.returncode, json.loads(done.stdout)

    def help_text(self) -> str:
        """Return the help of ``muninn search`` as one line.

        Returns:
            The help text with each run of white space as one space.
        """
        done = self.run_cli("search", "--help")
        self.assertEqual(done.returncode, 2)
        return " ".join(done.stderr.split())

    def test_unknown_kind_lists_the_valid_kinds(self) -> None:
        code, out = self.answer(
            "search", "zebra", "--all-projects", "--kind", "replies"
        )
        self.assertEqual(code, 2)
        self.assertEqual(out.get("error"), "bad_kind")
        self.assertEqual(out.get("valid_kinds"), list(ALL_KINDS))

    def test_kind_help_names_each_kind(self) -> None:
        text = self.help_text()
        for kind in ALL_KINDS:
            with self.subTest(kind=kind):
                self.assertIn(kind, text)

    def test_limit_help_names_the_page_size_and_the_next_page(self) -> None:
        text = self.help_text()
        self.assertIn("6 KiB", text)
        self.assertIn("--page 2", text)

    def test_unknown_origin_lists_the_known_origins(self) -> None:
        for command in READERS:
            with self.subTest(command=command):
                code, out = self.answer(*command, "--origin", "nosuch")
                self.assertEqual(code, 2)
                self.assertEqual(out.get("error"), "bad_origin")
                known = sorted(out.get("known_origins") or [])
                self.assertEqual(known, sorted(["local", PEER]))

    def test_local_an_id_and_a_label_are_correct(self) -> None:
        for command in READERS:
            for value in ("local", PEER, "peer"):
                with self.subTest(command=command, value=value):
                    code, out = self.answer(*command, "--origin", value)
                    self.assertEqual(code, 0, out)
                    self.assertNotIn("error", out)

    def test_local_origin_finds_local_hits(self) -> None:
        code, out = self.answer(*READERS[0], "--origin", "local")
        self.assertEqual(code, 0, out)
        self.assertEqual([h["ref"] for h in out["hits"]], ["codex:t1:1.1"])

    def test_label_finds_the_data_of_its_origin(self) -> None:
        source = self.add_source("p1")
        self.add_event(source, self.repo, "zebra peer words")
        self.rw.execute(
            "UPDATE source SET origin = ? WHERE id = ?", (PEER, source)
        )
        self.rw.commit()
        code, out = self.answer(*READERS[0], "--origin", "peer")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["hits"])
        self.assertEqual({h["origin"] for h in out["hits"]}, {PEER})

    def test_label_of_two_origins_is_refused(self) -> None:
        for ident in TWINS:
            self.add_origin(ident, "twin")
        for command in READERS:
            with self.subTest(command=command):
                code, out = self.answer(*command, "--origin", "twin")
                self.assertEqual(code, 2)
                self.assertEqual(out.get("error"), "bad_origin")
                known = sorted(out.get("known_origins") or [])
                self.assertEqual(known, sorted(["local", PEER, *TWINS]))
