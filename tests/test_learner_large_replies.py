"""Check that large assistant replies do not fail a whole part."""

from __future__ import annotations

from typing import Any

from tests.learner_run_support import LearnerRunCase, item
from tests.test_classify import reply, user_msg


class LargeReplyTests(LearnerRunCase):
    """Each cited reply fits the commit when its part was admitted."""

    def test_items_with_large_context_replies_are_saved(self) -> None:
        records: list[dict[str, Any]] = []
        items: list[dict[str, Any]] = []
        for number in range(2):
            line = 3 + 2 * number
            records.append(reply(line - 2, "word " * 40_000))
            records.append(user_msg(line - 1, f"wish {number}"))
            items.append(
                item(f"Wish {number}.", line, f"wish {number}", line - 1)
            )
        records.append(reply(5, "ok"))
        self.set_plan(items=items)
        self.queue_records(records)
        self.drain()
        self.assertEqual(self.sentences(), ["Wish 0.", "Wish 1."])
