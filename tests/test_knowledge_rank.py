"""Knowledge search puts the best match first, then the newest."""

from __future__ import annotations

from typing import Any

from muninn import query
from tests.knowledge_context_support import KnowledgeContextCase
from tests.test_cli_learning import CliLearningCase

QUERY = "zebra cache evict"


class KnowledgeRankTests(CliLearningCase, KnowledgeContextCase):
    """``know search`` and the knowledge of ``search`` rank by match."""

    def notes(self) -> tuple[str, list[str]]:
        """Store one full match, then three newer notes that match less.

        Returns:
            The full match and the three partial matches, oldest first.
        """
        best = self.add(
            content="Evict the zebra cache after each rebuild.",
            created_at=13.0,
        )
        rest = [
            self.add(
                content=f"Keep the cache note {word}.",
                created_at=14.0 + at,
            )
            for at, word in enumerate(("alpha", "bravo", "charlie"))
        ]
        return best, rest

    @staticmethod
    def ids(entries: list[dict[str, Any]]) -> list[str]:
        """Return the knowledge IDs of a list of entries.

        Args:
            entries: The ``knowledge`` list of an answer.

        Returns:
            The IDs in the order of the answer.
        """
        return [str(entry["id"]) for entry in entries]

    def test_know_search_puts_the_full_match_first(self) -> None:
        best, rest = self.notes()
        code, out = self.call("know", "search", QUERY)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.ids(out["knowledge"]), [best, *rest[::-1]])

    def test_search_shows_the_full_match_among_its_three(self) -> None:
        best, rest = self.notes()
        cwd = self.row("SELECT cwd FROM event LIMIT 1")[0]
        out = query.search(self.conn, QUERY, cwd=cwd, env={})
        self.assertEqual(self.ids(out["knowledge"]), [best, rest[2], rest[1]])

    def test_know_list_keeps_the_newest_first(self) -> None:
        best, rest = self.notes()
        code, out = self.call("know", "list")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.ids(out["knowledge"]), [*rest[::-1], best])
