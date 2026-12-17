"""The cut of ``SESSIONS_LIMIT`` uses the same filter as the start blocks."""

from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from muninn import obs_start_ratings
from muninn.obs_log import START_CMD
from muninn.obs_start_ratings import SESSIONS_LIMIT, start_blocks
from tools import relevance
from tools.relevance import cut_sessions

GOOD_ID = "K_" + "a" * 32
EXTRA = 3
CLOSED = 4
KEYWORD = 5
BASE = SESSIONS_LIMIT
WRITES: list[str] = []

Blocks = Callable[[Path], list[dict[str, object]]]


def call(actor: str, ids: list[str], at: float = 1.0) -> str:
    """Give one start call as a log line."""
    record = {
        "cmd": START_CMD,
        "actor": actor,
        "at": at,
        "knowledge_ids": ids,
    }
    return json.dumps(record)


def write_logs(logs: Path, lines: list[str]) -> None:
    """Write the lines as the call log of a data folder."""
    (logs / "calls.jsonl").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )


def sessions(count: int) -> list[str]:
    """Give one start call for each of ``count`` sessions."""
    return [
        call(f"claude:s{index}", [GOOD_ID], float(index + 1))
        for index in range(count)
    ]


def fake_blocks(home: Path, extra: int, limit: int) -> list[dict[str, object]]:
    """Give ``BASE + extra`` blocks, cut at ``limit``.

    Each fake reads ``SESSIONS_LIMIT`` in its own body and gives it
    here. So the copy's ``sys.maxsize`` reaches the cut.
    """
    block: dict[str, object] = {"home": str(home)}
    return [block] * min(BASE + extra, limit)


def with_default(home: Path, extra: int = EXTRA) -> list[dict[str, object]]:
    """Give the fake blocks with a positional default."""
    return fake_blocks(home, extra, SESSIONS_LIMIT)


def with_keyword(
    home: Path, *, extra: int = KEYWORD
) -> list[dict[str, object]]:
    """Give the fake blocks with a keyword-only default."""
    return fake_blocks(home, extra, SESSIONS_LIMIT)


def with_closure(extra: int) -> Blocks:
    """Give a fake ``start_blocks`` that reads ``extra`` from a closure."""

    def blocks(home: Path) -> list[dict[str, object]]:
        """Give the fake blocks with the closed ``extra``."""
        return fake_blocks(home, extra, SESSIONS_LIMIT)

    return blocks


def with_all(extra: int) -> Callable[..., list[dict[str, object]]]:
    """Give a fake with a default, a keyword default and a closure."""

    def blocks(
        home: Path, more: int = EXTRA, *, most: int = KEYWORD
    ) -> list[dict[str, object]]:
        """Add the closed value and the two defaults."""
        total = extra + more + most
        return fake_blocks(home, total, SESSIONS_LIMIT)

    return blocks


class Watched(types.ModuleType):
    """A module type that notes each write to an attribute."""

    def __setattr__(self, name: str, value: object) -> None:
        """Note the write, then do it."""
        WRITES.append(f"{self.__name__}.{name}")
        super().__setattr__(name, value)


def muninn_modules() -> list[types.ModuleType]:
    """Give each loaded ``muninn`` module of the plain module type."""
    return [
        module
        for name, module in sorted(sys.modules.items())
        if (name == "muninn" or name.startswith("muninn."))
        and type(module) is types.ModuleType
    ]


class CutTests(unittest.TestCase):
    """The cut counts only the sessions that ``start_blocks`` keeps."""

    def test_an_actor_with_only_bad_ids_is_not_cut(self) -> None:
        limit = obs_start_ratings.SESSIONS_LIMIT
        with tempfile.TemporaryDirectory() as tmp:
            logs = Path(tmp)
            lines = [
                call("claude:good1", [GOOD_ID]),
                call("claude:good2", [GOOD_ID]),
                call("claude:bad1", ["not-an-item"]),
            ]
            write_logs(logs, lines)
            self.assertEqual(cut_sessions(logs, 1), 1)
            self.assertEqual(cut_sessions(logs, 2), 0)
            self.assertEqual(obs_start_ratings.SESSIONS_LIMIT, limit)

    def test_limit_cuts_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            logs = Path(tmp)
            write_logs(logs, sessions(SESSIONS_LIMIT + EXTRA))
            kept = len(start_blocks(logs))
            self.assertEqual(kept, SESSIONS_LIMIT)
            self.assertEqual(cut_sessions(logs, kept), EXTRA)
            self.assertEqual(len(start_blocks(logs)), SESSIONS_LIMIT)

    def test_no_muninn_module_changes(self) -> None:
        modules = muninn_modules()
        self.assertIn(obs_start_ratings, modules)
        cut = -1
        writes: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            logs = Path(tmp)
            write_logs(logs, sessions(SESSIONS_LIMIT + EXTRA))
            kept = len(start_blocks(logs))
            WRITES.clear()
            for module in modules:
                module.__class__ = Watched
            try:
                cut = cut_sessions(logs, kept)
                writes = list(WRITES)
            finally:
                for module in modules:
                    module.__class__ = types.ModuleType
                WRITES.clear()
        self.assertEqual(writes, [])
        self.assertEqual(cut, EXTRA)
        self.assertEqual(obs_start_ratings.SESSIONS_LIMIT, SESSIONS_LIMIT)


class CopyTests(unittest.TestCase):
    """The copy keeps the defaults and the closure of ``start_blocks``."""

    def cut(self, fake: Callable[..., list[dict[str, object]]]) -> int:
        """Give the cut with ``fake`` as ``start_blocks``."""
        with tempfile.TemporaryDirectory() as tmp:
            logs = Path(tmp)
            with mock.patch.object(relevance, "start_blocks", fake):
                return cut_sessions(logs, SESSIONS_LIMIT)

    def test_copy_keeps_positional_default(self) -> None:
        self.assertEqual(self.cut(with_default), EXTRA)
        self.assertEqual(with_default.__defaults__, (EXTRA,))

    def test_copy_keeps_keyword_default(self) -> None:
        self.assertEqual(self.cut(with_keyword), KEYWORD)
        self.assertEqual(with_keyword.__kwdefaults__, {"extra": KEYWORD})

    def test_copy_keeps_closure(self) -> None:
        self.assertEqual(self.cut(with_closure(CLOSED)), CLOSED)

    def test_copy_keeps_all_three(self) -> None:
        fake = with_all(CLOSED)
        self.assertEqual(self.cut(fake), CLOSED + EXTRA + KEYWORD)

    def test_real_function_keeps_the_limit(self) -> None:
        fake = with_all(CLOSED)
        with tempfile.TemporaryDirectory() as tmp:
            logs = Path(tmp)
            self.assertEqual(len(fake(logs)), SESSIONS_LIMIT)
            self.assertEqual(len(with_default(logs)), SESSIONS_LIMIT)
        self.assertIs(relevance.start_blocks, start_blocks)


if __name__ == "__main__":
    unittest.main()
