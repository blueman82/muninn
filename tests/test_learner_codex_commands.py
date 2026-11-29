"""Check that a Codex run saves items only after read commands."""

from __future__ import annotations

import shlex

from tests.learner_run_support import ROOT, LearnerRunCase, item

LAUNCHER = shlex.quote(str(ROOT / "bin" / "muninn"))
SENTENCE = "Use zebra storage."


class CodexCommandTests(LearnerRunCase):
    """The fake Codex runs one command in a shell and then answers."""

    def learn_after(self, command: str) -> None:
        """Learn one part with a Codex run of this command."""
        items = [item(SENTENCE, 2, "use zebra storage")]
        self.set_plan(items=items, command=command)
        self.queue("use zebra storage", "ok")
        self.provider("codex")
        self.drain()
        self.assertEqual(len(self.runs()), 1)

    def test_cat_command_refuses_the_answer(self) -> None:
        self.learn_after("cat notes.txt")
        self.assertEqual(self.stored(), [])
        self.assertEqual(
            self.value("SELECT error_code FROM review_attempt"),
            "rejected_validation",
        )

    def test_muninn_search_command_passes(self) -> None:
        self.learn_after(f"{LAUNCHER} search zebra")
        self.assertEqual(self.sentences(), [SENTENCE])
