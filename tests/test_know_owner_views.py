"""Check that the owner views give the full cited owner messages."""

from __future__ import annotations

from tests.test_cli_learning import CliLearningCase

OWNER = "Use Python for this project."


class OwnerProofViewTests(CliLearningCase):
    """``know list`` and ``know show`` keep their proofs."""

    def check_views(self, message: str) -> None:
        """Save one note and read its proof from both owner views.

        Args:
            message: Owner message that the stored evidence holds.
        """
        code, receipt = self.propose()
        self.assertEqual(code, 0, receipt)
        ident = receipt["applied"][0]["knowledge_id"]
        self.conn.execute(
            "UPDATE review_evidence SET excerpt=? WHERE id=?",
            (message, self.evidence[0].id),
        )
        proof = [f"[owner] {message}"]
        code, listed = self.call("know", "list")
        self.assertEqual(code, 0, listed)
        self.assertEqual(listed["proofs"], {ident: proof})
        code, shown = self.call("know", "show", ident)
        self.assertEqual(code, 0, shown)
        self.assertEqual(shown["proof"], proof)

    def test_list_and_show_give_the_full_owner_message(self) -> None:
        self.check_views(OWNER)

    def test_list_and_show_give_a_long_owner_message(self) -> None:
        message = "Keep every detail. " * 120
        self.assertGreater(len(message.encode()), 2000)
        self.check_views(message)
