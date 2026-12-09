"""Check the start-block line that points to more memories.

Synthetic rows in temp dirs. No test calls a model.
"""

from __future__ import annotations

import re
import time
import unittest

from muninn import hook, hook_start, knowledge_push
from muninn.hook_banner import more_line
from muninn.knowledge_models import KnowledgeContext
from tests.hook_support import HookCase

CODE = re.compile(r"^▓ \d+: (K_[0-9a-f]{32})$", re.M)
OLD = "before you write code"
WHEN = (
    "When the task needs project history, run muninn know search"
    ' "terms from the task" in the project directory. To browse more'
    " notes, run "
)
TASK_SEARCH = 'muninn know search "terms from the task"'
SEARCH = "muninn search"
PAGE = "muninn know context --page"
CODEX = " --provider codex"
PROVIDERS = (
    ("claude", hook.BLOCK_LIMIT, ""),
    ("codex", hook.CODEX_BLOCK_LIMIT, CODEX),
)


class MoreLineTests(unittest.TestCase):
    """Name a task search, then the page command, in one short line."""

    def test_line_is_the_one_of_the_owner(self) -> None:
        line = more_line(5, 3, "")
        self.assertEqual(line, f"▓ 5 more memories. {WHEN}{PAGE} 3")
        self.assertEqual(line.splitlines(), [line])

    def test_line_does_not_say_before_you_write_code(self) -> None:
        for flag in ("", CODEX):
            with self.subTest(flag=flag):
                self.assertNotIn(OLD, more_line(5, 3, flag).lower())

    def test_line_names_task_search_before_the_page(self) -> None:
        for flag in ("", CODEX):
            with self.subTest(flag=flag):
                line = more_line(5, 3, flag)
                self.assertIn(WHEN + PAGE, line)
                self.assertLess(line.index(TASK_SEARCH), line.index(PAGE))
                self.assertNotIn(SEARCH, line)

    def test_codex_flag_ends_the_line(self) -> None:
        line = more_line(12, 4, CODEX)
        self.assertEqual(line, f"▓ 12 more memories. {WHEN}{PAGE} 4{CODEX}")


class StartBlockTests(HookCase):
    """Show the line in the start block and on each page."""

    def setUp(self) -> None:
        super().setUp()
        self.ids = [
            self.add(
                content=f"Memory {i}: " + "detail " * 60, created_at=20.0 + i
            )
            for i in range(12)
        ]

    def everything(self) -> KnowledgeContext:
        """Read every eligible memory without a byte cap."""
        return knowledge_push.knowledge_context(
            self.conn, self.scope, None, time.time()
        )

    def test_start_block_has_the_line_in_each_provider_limit(self) -> None:
        for provider, limit, flag in PROVIDERS:
            with self.subTest(provider=provider):
                start = self.body(self.start_hook(provider))
                self.assertLessEqual(len(start.encode()), limit)
                shown = len(CODE.findall(start))
                self.assertTrue(0 < shown < len(self.ids))
                left = len(self.ids) - shown
                self.assertIn(
                    f"▓ {left} more memories. {WHEN}{PAGE} 2{flag}",
                    start.splitlines(),
                )
                self.assertNotIn(OLD, start.lower())

    def test_each_page_has_the_line_in_each_provider_limit(self) -> None:
        context = self.everything()
        newest = list(reversed(self.ids))
        for provider, limit, flag in PROVIDERS:
            with self.subTest(provider=provider):
                seen: list[str] = []
                number = 0
                while len(seen) < len(newest):
                    number += 1
                    page = hook_start.render_page(
                        context, "repo", number, limit=limit, flag=flag
                    )
                    self.assertLessEqual(len(page.encode()), limit)
                    seen += CODE.findall(page)
                    left = len(newest) - len(seen)
                    if left:
                        self.assertIn(
                            f"▓ {left} more memories. {WHEN}{PAGE}"
                            f" {number + 1}{flag}",
                            page.splitlines(),
                        )
                    else:
                        self.assertNotIn("more memories", page)
                    self.assertNotIn(OLD, page.lower())
                self.assertEqual(seen, newest)
                self.assertGreater(number, 1)


class NearLimitTests(HookCase):
    """Keep the line with the Codex flag in limits near each limit."""

    def test_block_and_pages_fit_with_the_codex_flag(self) -> None:
        for i in range(40):
            text = f"M{i} " + "x" * (100 + i * 7 % 50)
            self.add(content=text, created_at=i)
        context = knowledge_push.knowledge_context(
            self.conn, self.scope, None, time.time()
        )
        for base in (hook.BLOCK_LIMIT, hook.CODEX_BLOCK_LIMIT):
            for limit in range(base - 200, base + 1, 20):
                with self.subTest(limit=limit):
                    block, shown = hook_start.render_block(
                        context, "repo", limit=limit, flag=CODEX
                    )
                    self.assertLessEqual(len(block.encode()), limit)
                    self.assertTrue(shown)
                    left = 40 - len(shown)
                    self.assertGreater(left, 0)
                    more = f"▓ {left} more memories. {WHEN}{PAGE} 2{CODEX}"
                    self.assertIn(more, block.splitlines())
                    total = 0
                    number = 0
                    while total < 40:
                        number += 1
                        page = hook_start.render_page(
                            context, "repo", number, limit=limit, flag=CODEX
                        )
                        self.assertLessEqual(len(page.encode()), limit)
                        total += len(CODE.findall(page))
                    self.assertEqual(total, 40)
