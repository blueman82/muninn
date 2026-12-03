"""Current knowledge: only guidance with live support is eligible.

Synthetic rows in temp dirs; nothing touches a live data dir or a provider
root.
"""

from __future__ import annotations

from muninn import knowledge_read
from tests.hook_support import HookCase


class UserCitedKnowledgeTests(HookCase):
    """Only current applicable guidance with live support is pushed."""

    def via(self, evidence: int, *, content: str) -> str:
        """Create a note using selected prompt or reply support."""
        return self.add(
            evidence_refs=[self.evidence[evidence].id], content=content
        )

    def test_current_eligibility_uses_live_support_not_actor_or_role_aliases(
        self,
    ) -> None:
        reply = self.via(1, content="reply supported")
        user = self.via(0, content="prompt supported")
        both = self.add(
            content="both supported",
            evidence_refs=[e.id for e in self.evidence],
        )
        unsupported = self.add(content="unsupported")
        self.conn.execute(
            "DELETE FROM knowledge_support WHERE knowledge_id=?",
            (unsupported,),
        )

        def ids() -> set[str]:
            return {
                view.id
                for view in knowledge_read.current_knowledge(
                    self.conn, self.scope, 20.0
                )
            }

        self.assertEqual(ids(), {reply, user, both})
        self.conn.execute(
            "UPDATE review_evidence SET state='erased' WHERE id=?",
            (self.evidence[0].id,),
        )
        self.assertEqual(ids(), {reply})
        self.assertNotIn(unsupported, ids())
