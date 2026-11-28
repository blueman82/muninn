"""Check that a reply from a different project refuses its item only."""

from __future__ import annotations

from tests.learner_run_support import LearnerRunCase, item
from tests.test_classify import reply, turn_context, user_msg


class ReplyProjectTests(LearnerRunCase):
    """Muninn still saves the other items of the same answer."""

    def test_reply_of_a_different_project_refuses_its_item_only(self) -> None:
        other = self.tmp / "other"
        other.mkdir()
        path = self.queue("hello", "ok")
        self.drain()
        self.append(
            path,
            [
                turn_context(3, str(other)),
                reply(4, "Shall I use pytest?"),
                turn_context(5, str(self.repo)),
                user_msg(6, "yes"),
                user_msg(7, "use tabs"),
            ],
        )
        self.run_ingest()
        self.set_plan(
            items=[
                item("Use pytest.", 7, "yes", context=5),
                item("Use tabs.", 8, "use tabs"),
            ]
        )
        self.drain()
        self.assertEqual(self.sentences(), ["Use tabs."])
