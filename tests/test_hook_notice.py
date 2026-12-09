"""The SessionStart line for the human: counts only, never memory text.

Synthetic rows in temp dirs; nothing touches a live data dir or a provider
root.
"""

from __future__ import annotations

from unittest import mock

from muninn import hook, hook_frame, review_settings
from tests.hook_support import CLOSE, OPEN, HookCase

SEE = "memories. To see them: muninn know context"


class SessionStartNoticeTests(HookCase):
    """The ``systemMessage`` of SessionStart."""

    def nine_of_twelve(self) -> list[str]:
        """Add 12 notes of which page 1 holds nine; return those nine."""
        for n in (1, 2):
            self.add(content=f"older zebra rule {n}", created_at=10.0 + n)
        big = self.add(content="big zebra rule", created_at=13.0)
        self.replace_text(big, "zebra " * 1000)
        shown = [
            self.add(content=f"zebra rule {n}", created_at=30.0 + n)
            for n in range(9)
        ]
        return shown[::-1]

    def test_nine_of_twelve_gives_one_line_with_counts(self) -> None:
        shown = self.nine_of_twelve()
        for provider in ("claude", "codex"):
            with self.subTest(provider):
                out = self.start_hook(provider)
                self.assertIn(" · 9 of 12", self.body(out))
                self.assertEqual(
                    out["systemMessage"], f"muninn: the AI got 9 of 12 {SEE}"
                )
                message = str(out["systemMessage"])
                self.assertEqual(message.splitlines(), [message])
                self.assertNotIn("K_", message)
                self.assertNotIn("zebra", message)
                for ident in shown:
                    self.assertIn(ident, self.body(out))

    def test_the_block_for_the_ai_is_unchanged(self) -> None:
        shown = self.nine_of_twelve()
        bar = "▓" * 72
        expected = [
            OPEN,
            hook_frame.USAGE,
            bar,
            "▓ MUNINN MEMORY · repo · 9 of 12",
            "",
            *[f"{n}. zebra rule {9 - n}" for n in range(1, 10)],
            "",
            *[f"▓ {n}: {ident}" for n, ident in enumerate(shown, 1)],
            "▓ 3 more memories. When the task needs project history, run"
            ' muninn know search "terms from the task" in the project'
            " directory. To browse more notes, run muninn know context"
            " --page 2",
            bar,
            hook_frame.SEARCH_HINT,
            hook_frame.OPEN_HINT,
            hook_frame.RATE_HINT,
            CLOSE,
        ]
        self.assertEqual(self.body(self.start_hook()), "\n".join(expected))

    def test_the_total_counts_notes_and_guides(self) -> None:
        self.add(content="zebra rule")
        self.guide()
        out = self.start_hook()
        self.assertEqual(
            out["systemMessage"], f"muninn: the AI got 2 of 2 {SEE}"
        )
        self.assertNotIn("Python guide", str(out["systemMessage"]))

    def test_no_room_for_a_memory_keeps_the_old_message(self) -> None:
        self.add(content="zebra rule")
        with mock.patch.object(hook, "BLOCK_LIMIT", len(OPEN) + 400):
            out = self.start_hook()
        self.assertEqual(
            out["systemMessage"],
            "muninn: memory loaded (knowledge omitted by byte limit)",
        )

    def test_the_learning_notice_replaces_the_counts(self) -> None:
        self.add(content="zebra rule")
        review_settings.save(self.home, review_settings.Settings())
        out = self.start_hook()
        self.assertEqual(
            out["systemMessage"],
            "Muninn learning is off. Run muninn learn on to turn it on, "
            "or muninn doctor --pretty to check.",
        )
