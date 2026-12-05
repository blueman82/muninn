"""Erase in a bundle of many sessions: set deletes and a count-only dry run.

Synthetic Codex rollouts, temp homes and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import re
import shutil
import sqlite3
import unittest
from collections.abc import Generator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any
from unittest import mock

from tests.classify_support import codex_meta, reply, user_msg
from tests.ingest_support import TID, primary, rollout
from tests.store_merge_support import MergeCase
from tests.store_move_support import REF, WORD, MoveCase, rows, sha
from tests.test_cli_learning import CliLearningCase

MANY = 60
SHARE = "0199eeee-0000-4000-8000-000000000001"
OTHER = "0199abab-0000-4000-8000-000000000001"
LABEL = "Ana Example"
SHARED_WORD = "saffronkettle"
SHARED_TEXT = f"the shared opening line {SHARED_WORD}"
MANY_WORD = "pebblecomet"
SCHEMA = "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY 1, 2"
ORPHAN_TEXT = (
    "SELECT count(*) FROM event_text"
    " WHERE id NOT IN (SELECT text_id FROM event_row)"
)
ORPHAN_LINE = (
    "SELECT count(*) FROM raw_line"
    " WHERE id NOT IN (SELECT raw_id FROM source_line)"
)
SHARE_LINES = (
    "SELECT count(*) FROM source_line l"
    " JOIN source s ON s.id = l.source_id"
    " JOIN raw_line r ON r.id = l.raw_id"
    f" WHERE s.session_root = '{SHARE}'"
)
TOMBS_OF = "SELECT count(*) FROM tombstone WHERE session_root = '{}'"
EVENTS_OF = (
    "SELECT count(*) FROM event_row e"
    " JOIN source s ON s.id = e.source_id"
    " WHERE s.session_root = '{}'"
)
WRITES = ("DELETE", "UPDATE", "ROLLBACK")
_CONNECT = sqlite3.connect


def removed_id(n: int) -> str:
    """Return the session id of the removed session number ``n``.

    Args:
        n: The number of the session.

    Returns:
        A Codex session id.
    """
    return f"0199dddd-0000-4000-8000-{n:012d}"


@contextmanager
def traced() -> Generator[list[str]]:
    """Record each SQL statement of each connection opened in the block.

    Yields:
        The statements, in the order that SQLite runs them.
    """
    seen: list[str] = []

    def connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        conn = _CONNECT(*args, **kwargs)
        conn.set_trace_callback(seen.append)
        return conn

    with mock.patch.object(sqlite3, "connect", connect):
        yield seen


def distinct(seen: list[str], verb: str) -> set[str]:
    """Return the distinct statements that start with a verb.

    Args:
        seen: The traced statements.
        verb: An upper-case SQL verb, for example ``DELETE``.

    Returns:
        The distinct statements of that verb.
    """
    return {s for s in seen if s.lstrip().upper().startswith(verb)}


def places(seen: list[str], pattern: str) -> list[int]:
    """Return the positions of the statements that match a pattern.

    Args:
        seen: The traced statements.
        pattern: A regular expression, matched from the start.

    Returns:
        The positions, in order.
    """
    found = re.compile(pattern, re.IGNORECASE)
    return [i for i, s in enumerate(seen) if found.match(s.lstrip())]


def bundle_count(bundle: Path, sql: str) -> int:
    """Run one count query on the store of a bundle.

    Args:
        bundle: The bundle folder.
        sql: A SELECT that gives one number.

    Returns:
        The number.
    """
    return int(rows(bundle, sql)[0][0])


class CountCheck(unittest.TestCase):
    """Compare a traced dry run with the erase with --yes."""

    def check_writes(self, seen: list[str]) -> None:
        """Require a dry run with no write statement.

        Args:
            seen: The traced statements of the dry run.
        """
        for verb in WRITES:
            self.assertEqual(distinct(seen, verb), set(), verb)

    def check_same(self, dry: dict[str, Any], out: dict[str, Any]) -> None:
        """Require equal answers from a dry run and from --yes.

        Args:
            dry: The answer of the dry run.
            out: The answer of the erase with --yes.
        """
        self.assertIs(dry["dry_run"], True)
        self.assertIs(out["dry_run"], False)
        self.assertEqual(out["mode"], dry["mode"])
        self.assertEqual(out["removed"], dry["removed"])
        self.assertEqual(out["kept_sessions"], dry["kept_sessions"])


class ManySessionCase(MoveCase, CountCheck):
    """Computer A has three kept sessions and many sessions to remove."""

    def setUp(self) -> None:
        super().setUp()
        other = self.tmp / "homeA" / "other"
        (other / ".git").mkdir(parents=True)
        self.write(
            rollout(SHARE),
            [
                codex_meta("user", SHARE, cwd=str(self.repo)),
                user_msg(1, SHARED_TEXT),
                reply(2, "the kept answer"),
            ],
        )
        for n in range(1, MANY + 1):
            ident = removed_id(n)
            records = [
                codex_meta("user", ident, cwd=str(other)),
                user_msg(1, SHARED_TEXT),
                reply(2, f"note {MANY_WORD} number {n}"),
            ]
            self.write(rollout(ident), records)
        self.ok("ingest")
        self.export()

    def erase(self, *argv: str) -> tuple[dict[str, Any], list[str]]:
        """Run ``muninn erase --bundle`` and trace its SQL.

        Args:
            *argv: More flags.

        Returns:
            The JSON answer and the traced statements.
        """
        with traced() as seen:
            code, out, _ = self.muninn(
                "erase", "--bundle", str(self.bundle), *argv
            )
        self.assertEqual(code, 0, out)
        return out, seen

    def count(self, sql: str) -> int:
        """Run one count query on the store of the bundle.

        Args:
            sql: A SELECT that gives one number.

        Returns:
            The number.
        """
        return bundle_count(self.bundle, sql)

    def hashes(self) -> dict[str, str]:
        """Hash each file of the bundle folder.

        Returns:
            File name to hex SHA-256.
        """
        return {p.name: sha(p) for p in sorted(self.bundle.iterdir())}

    def fts_hits(self, word: str) -> int:
        """Count the event FTS rows of the bundle store that hold a word.

        Args:
            word: One plain word.

        Returns:
            The number of rows.
        """
        sql = f"SELECT count(*) FROM event_fts WHERE event_fts MATCH '{word}'"
        return self.count(sql)

    def same_counts(self, *argv: str) -> dict[str, Any]:
        """Require a write-free dry run with the counts of ``--yes``.

        Args:
            *argv: The selectors.

        Returns:
            The answer of the erase with ``--yes``.
        """
        events = self.count("SELECT count(*) FROM event_row")
        raw = self.count("SELECT count(*) FROM raw_line")
        dry, seen = self.erase(*argv, "--dry-run")
        self.check_writes(seen)
        out, _ = self.erase(*argv, "--yes")
        self.check_same(dry, out)
        left = self.count("SELECT count(*) FROM event_row")
        self.assertEqual(left, events - dry["removed"]["events"])
        left = self.count("SELECT count(*) FROM raw_line")
        self.assertEqual(left, raw - dry["removed"]["raw_lines"])
        return out


class DryRunTests(ManySessionCase):
    """The dry run counts with SELECT queries and deletes nothing."""

    def test_dry_run_runs_no_delete_and_no_rollback(self) -> None:
        before = self.hashes()
        keep = ("--keep-scope", str(self.repo), "--dry-run")
        out, seen = self.erase(*keep)
        self.assertIs(out["dry_run"], True)
        self.assertEqual(out["removed"]["sessions"], MANY)
        self.assertEqual(out["removed"]["sources"], MANY)
        self.assertEqual(out["kept_sessions"], 3)
        self.check_writes(seen)
        self.assertEqual(self.hashes(), before)

    def test_dry_run_queries_do_not_grow_with_the_sources(self) -> None:
        keep = ("--keep-scope", str(self.repo), "--dry-run")
        _, seen = self.erase(*keep)
        self.assertLess(len(distinct(seen, "SELECT")), MANY)

    def test_keep_counts_equal_the_erase(self) -> None:
        before = self.count(SHARE_LINES)
        out = self.same_counts("--keep-scope", str(self.repo))
        self.assertEqual(out["removed"]["sessions"], MANY)
        self.assertEqual(out["residue"], 0)
        self.assertEqual(self.count(SHARE_LINES), before)

    def test_keep_counts_of_tombstones_equal_the_erase(self) -> None:
        out = self.same_counts("--keep-session", SHARE)
        self.assertEqual(out["removed"]["sessions"], MANY + 2)
        self.assertGreater(out["removed"]["tombstones"], 0)
        self.assertGreater(out["removed"]["journal_lines"], 0)
        self.assertEqual(out["kept_sessions"], 1)

    def test_session_counts_equal_the_erase(self) -> None:
        out = self.same_counts("--session", removed_id(7))
        self.assertEqual(out["removed"]["sessions"], 1)

    def test_event_counts_equal_the_erase(self) -> None:
        out = self.same_counts("--event", REF)
        self.assertEqual(out["mode"], "event")
        self.assertEqual(out["removed"]["sessions"], 0)
        self.assertGreater(out["removed"]["events"], 0)

    def test_match_counts_equal_the_erase(self) -> None:
        out = self.same_counts("--match", MANY_WORD)
        self.assertEqual(out["removed"]["sessions"], 0)
        self.assertGreater(out["removed"]["events"], 0)


class SetDeleteTests(ManySessionCase):
    """The erase with --yes deletes in sets, with the row triggers off."""

    def test_keep_erase_deletes_in_sets(self) -> None:
        _, seen = self.erase("--keep-scope", str(self.repo), "--yes")
        self.assertLess(len(distinct(seen, "DELETE")), MANY)

    def test_match_erase_deletes_in_sets(self) -> None:
        _, seen = self.erase("--match", MANY_WORD, "--yes")
        self.assertLess(len(distinct(seen, "DELETE")), MANY)

    def test_row_triggers_are_off_during_the_deletes(self) -> None:
        _, seen = self.erase("--keep-scope", str(self.repo), "--yes")
        commit = places(seen, r"(COMMIT|END)\b")
        for table, trigger in (
            ("event_row", "event_ad"),
            ("source_line", "source_line_ad"),
        ):
            drop = places(seen, rf"DROP TRIGGER\b.*\b{trigger}\b")
            make = places(seen, rf"CREATE TRIGGER\b.*\b{trigger}\b")
            gone = places(seen, rf"DELETE FROM\s+\S*\b{table}\b")
            self.assertTrue(drop and make and gone, table)
            self.assertLess(drop[0], gone[0], table)
            self.assertLess(gone[-1], make[-1], table)
            after = [i for i in commit if i > make[-1]]
            self.assertTrue(after, table)


class ErasedStoreTests(ManySessionCase):
    """The erased store is whole, and its index holds only kept text."""

    def erased(self) -> list[tuple[Any, ...]]:
        """Erase all but the kept scope, and give the schema before it.

        Returns:
            The ``sqlite_schema`` rows before the erase.
        """
        schema = rows(self.bundle, SCHEMA)
        self.assertEqual(self.fts_hits(MANY_WORD), MANY)
        self.erase("--keep-scope", str(self.repo), "--yes")
        return schema

    def test_layout_stays_and_no_orphan_rows(self) -> None:
        schema = self.erased()
        self.assertEqual(rows(self.bundle, SCHEMA), schema)
        self.assertEqual(self.count(ORPHAN_TEXT), 0)
        self.assertEqual(self.count(ORPHAN_LINE), 0)

    def test_store_and_index_pass_their_checks(self) -> None:
        self.erased()
        check = rows(self.bundle, "PRAGMA integrity_check")
        self.assertEqual(check, [("ok",)])
        copy = self.tmp / "check.sqlite"
        shutil.copyfile(self.bundle / "muninn.sqlite", copy)
        with closing(_CONNECT(copy)) as conn:
            for table in ("event_fts", "knowledge_fts"):
                conn.execute(
                    f"INSERT INTO {table}({table}, rank)"
                    " VALUES('integrity-check', 1)"
                )

    def test_index_finds_kept_text_only(self) -> None:
        self.erased()
        self.assertGreater(self.fts_hits(WORD), 0)
        self.assertEqual(self.fts_hits(SHARED_WORD), 1)
        self.assertEqual(self.fts_hits(MANY_WORD), 0)

    def test_the_erased_bundle_imports(self) -> None:
        self.erased()
        self.fresh_install()
        self.ok("import", str(self.bundle))
        self.assertTrue(self.hits(WORD, "--all-projects"))
        self.assertTrue(self.hits(SHARED_WORD, "--all-projects"))
        self.assertEqual(self.hits(MANY_WORD, "--all-projects"), [])


class LiveEraseTests(ManySessionCase):
    """The erase of the live store still writes tombstones."""

    def test_live_session_erase_writes_a_tombstone(self) -> None:
        ident = removed_id(5)
        names = TOMBS_OF.format(ident)
        events = EVENTS_OF.format(ident)
        self.assertGreater(rows(self.home, events)[0][0], 0)
        self.ok("erase", "--session", ident, "--yes")
        self.assertGreater(rows(self.home, names)[0][0], 0)
        self.assertEqual(rows(self.home, events)[0][0], 0)


class OriginCountTests(MergeCase, CountCheck):
    """A colleague exports a store that holds the data of computer A."""

    def test_origin_counts_equal_the_erase(self) -> None:
        self.ok("export", "--to", str(self.bundle), "--label", LABEL)
        self.colleague()
        self.merge()
        from_b = self.tmp / "from-b"
        self.ok("export", "--to", str(from_b))
        argv = ("erase", "--bundle", str(from_b), "--origin", LABEL)
        with traced() as seen:
            dry = self.ok(*argv, "--dry-run")
        self.check_writes(seen)
        out = self.ok(*argv, "--yes")
        self.check_same(dry, out)
        self.assertEqual(out["mode"], "origin")
        self.assertGreater(out["removed"]["sessions"], 0)
        self.assertGreater(out["removed"]["tombstones"], 0)
        self.assertGreater(out["removed"]["journal_lines"], 0)


class KnowledgeCountTests(CliLearningCase, CountCheck):
    """One knowledge entry cites the session TID. OTHER cites nothing."""

    def setUp(self) -> None:
        super().setUp()
        self.write(rollout(OTHER), primary(OTHER))
        self.run_ingest()
        self.bundle = self.tmp / "bundle"
        code, receipt = self.propose()
        self.assertEqual(code, 0, receipt)
        code, out = self.call("export", "--to", str(self.bundle))
        self.assertEqual(code, 0, out)

    def erase(self, *argv: str) -> dict[str, Any]:
        """Run ``muninn erase --bundle`` and require exit 0.

        Args:
            *argv: More flags.

        Returns:
            The answer.
        """
        code, out = self.call("erase", "--bundle", str(self.bundle), *argv)
        self.assertEqual(code, 0, out)
        return out

    def test_knowledge_counts_equal_the_erase(self) -> None:
        sql = "SELECT count(*) FROM knowledge"
        before = bundle_count(self.bundle, sql)
        self.assertGreater(before, 0)
        with traced() as seen:
            dry = self.erase("--keep-session", OTHER, "--dry-run")
        self.check_writes(seen)
        out = self.erase("--keep-session", OTHER, "--yes")
        self.check_same(dry, out)
        self.assertEqual(out["removed"]["knowledge"], 1)
        self.assertEqual(bundle_count(self.bundle, sql), before - 1)
        self.assertEqual(bundle_count(self.bundle, EVENTS_OF.format(TID)), 0)
