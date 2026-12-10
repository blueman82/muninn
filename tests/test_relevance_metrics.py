"""The formulas of the relevance measure, with fixed numbers."""

from __future__ import annotations

import hashlib
import unittest
from datetime import UTC, datetime

from muninn.query import STOPWORDS
from tools import relevance_metrics as m

RARE_DF = {"alpha": 5, "beta": 1, "gamma": 1, "delta": 0}
RARE_TEXT = "alpha beta gamma delta alpha epsilon ab"


class RankTests(unittest.TestCase):
    """The rank is the position of the first relevant item."""

    def test_rank_of_second_item_is_two(self) -> None:
        self.assertEqual(m.rank(["x", "a", "b"], {"a", "b"}), 2)

    def test_rank_of_first_item_is_one(self) -> None:
        self.assertEqual(m.rank(["a", "a"], {"a"}), 1)

    def test_rank_is_zero_when_absent(self) -> None:
        self.assertEqual(m.rank(["x", "y"], {"a"}), 0)

    def test_rank_of_empty_list_is_zero(self) -> None:
        self.assertEqual(m.rank([], {"a"}), 0)


class RatioTests(unittest.TestCase):
    """A ratio has three decimals and 0 for a zero divisor."""

    def test_third(self) -> None:
        self.assertEqual(m.ratio(1, 3), 0.333)

    def test_two_thirds(self) -> None:
        self.assertEqual(m.ratio(2, 3), 0.667)

    def test_zero_divisor(self) -> None:
        self.assertEqual(m.ratio(5, 0), 0)


class RankSectionTests(unittest.TestCase):
    """found_at_K and mrr come from the ranks."""

    def test_fixed_ranks(self) -> None:
        got = m.rank_section([1, 2, 0, 4, 11, 3], [1, 3, 10])
        want = {
            "cases": 6,
            "found_at_1": 1,
            "found_at_3": 3,
            "found_at_10": 4,
            "mrr": 0.362,
        }
        self.assertEqual(got, want)

    def test_all_first(self) -> None:
        got = m.rank_section([1, 1, 1], [1, 3])
        want = {"cases": 3, "found_at_1": 3, "found_at_3": 3, "mrr": 1}
        self.assertEqual(got, want)

    def test_no_cases(self) -> None:
        got = m.rank_section([], [1, 3])
        want = {"cases": 0, "found_at_1": 0, "found_at_3": 0, "mrr": 0}
        self.assertEqual(got, want)


class NoiseAtTests(unittest.TestCase):
    """The sum of noise items in the first K hits of all cases."""

    def test_fixed_cases(self) -> None:
        cases = [
            (["a", "n1", "n2", "n3"], {"n1", "n2", "n3"}),
            (["n1"], {"n1"}),
            ([], {"x"}),
        ]
        self.assertEqual(m.noise_at(cases, 3), 3)

    def test_no_cases(self) -> None:
        self.assertEqual(m.noise_at([], 3), 0)


class RatingsSectionTests(unittest.TestCase):
    """Precision of rated items is useful over useful and noise."""

    def test_fixed_ratings(self) -> None:
        got = m.ratings_section(
            3, ["useful", "noise", "useful", "uncertain", "unassessed"]
        )
        want = {
            "sessions": 3,
            "useful": 2,
            "noise": 1,
            "uncertain": 1,
            "unassessed": 1,
            "precision": 0.667,
        }
        self.assertEqual(got, want)

    def test_no_ratings(self) -> None:
        want = {
            "sessions": 0,
            "useful": 0,
            "noise": 0,
            "uncertain": 0,
            "unassessed": 0,
            "precision": 0,
        }
        self.assertEqual(m.ratings_section(0, []), want)


class AutoRecallSectionTests(unittest.TestCase):
    """Labelled and unlabelled top hits of a recall-on method."""

    def test_fixed_cases(self) -> None:
        got = m.auto_recall_section(
            [True, False, None, True], [True, False, True]
        )
        want = {
            "cases": 4,
            "unlabelled": 3,
            "top1_relevant": 2,
            "top1_noise": 1,
            "silent": 1,
            "unverified_hits": 2,
            "precision": 0.667,
            "failures": 2,
        }
        self.assertEqual(got, want)

    def test_no_cases(self) -> None:
        want = {
            "cases": 0,
            "unlabelled": 0,
            "top1_relevant": 0,
            "top1_noise": 0,
            "silent": 0,
            "unverified_hits": 0,
            "precision": 0,
            "failures": 0,
        }
        self.assertEqual(m.auto_recall_section([], []), want)


class KnowledgeInSectionTests(unittest.TestCase):
    """Each item has one status. The failures list names the bad IDs."""

    def test_fixed_checks(self) -> None:
        got = m.knowledge_in_section(
            [
                ("K_b", "ok"),
                ("K_c", "claim_unsupported"),
                ("K_a", "line_changed"),
                ("K_d", "ok"),
            ]
        )
        want = {
            "cases": 4,
            "ok": 2,
            "evidence_not_live": 0,
            "line_missing": 0,
            "line_changed": 1,
            "excerpt_missing": 0,
            "claim_unsupported": 1,
            "failures": ["K_a", "K_c"],
        }
        self.assertEqual(got, want)

    def test_no_checks(self) -> None:
        got = m.knowledge_in_section([])
        self.assertEqual(got["cases"], 0)
        self.assertEqual(got["ok"], 0)
        self.assertEqual(got["failures"], [])


class SupportShareTests(unittest.TestCase):
    """The share of claim words that the cited text holds."""

    def test_two_of_three_words(self) -> None:
        got = m.support_share("zebra cache evict", ["evict zebra caches"])
        self.assertEqual(got, 0.667)

    def test_words_of_two_cited_texts(self) -> None:
        got = m.support_share("zebra cache", ["cache", "zebra here"])
        self.assertEqual(got, 1)

    def test_case_is_ignored(self) -> None:
        self.assertEqual(m.support_share("Zebra", ["ZEBRA"]), 1)

    def test_short_words_are_ignored(self) -> None:
        self.assertEqual(m.support_share("ox zebra", ["zebra"]), 1)

    def test_stopwords_are_ignored(self) -> None:
        word = min(w for w in STOPWORDS if len(w) >= 3 and w.isalpha())
        got = m.support_share(f"{word} zebra", ["zebra"])
        self.assertEqual(got, 1)

    def test_claim_with_no_words_gives_zero(self) -> None:
        self.assertEqual(m.support_share("", ["zebra"]), 0)

    def test_no_cited_text_gives_zero(self) -> None:
        self.assertEqual(m.support_share("zebra", []), 0)


class RareWordsTests(unittest.TestCase):
    """The rarest known words of a text, by frequency then position."""

    def test_two_rarest(self) -> None:
        got = m.rare_words(RARE_TEXT, RARE_DF, 2)
        self.assertEqual(got, ["beta", "gamma"])

    def test_unknown_and_zero_words_are_dropped(self) -> None:
        got = m.rare_words(RARE_TEXT, RARE_DF, 4)
        self.assertEqual(got, ["beta", "gamma", "alpha"])

    def test_upper_case_is_folded(self) -> None:
        got = m.rare_words("BETA Alpha", RARE_DF, 4)
        self.assertEqual(got, ["beta", "alpha"])

    def test_empty_text(self) -> None:
        self.assertEqual(m.rare_words("", RARE_DF, 4), [])


class UnratedTests(unittest.TestCase):
    """Each unrated item gets one status. The section counts them."""

    def test_request_time_is_the_first_rating_request(self) -> None:
        start = datetime(2026, 11, 30, 20, 11, tzinfo=UTC)
        self.assertEqual(m.RATE_REQUEST_AT, int(start.timestamp()))

    def test_sequence_of_the_checks(self) -> None:
        cases = [
            ((False, True, False, 1.0), "unresolved"),
            ((True, True, False, 1.0), "before_request"),
            ((True, False, False, 1.0), "missing"),
            ((True, False, True, 0.5), "used_unnamed"),
            ((True, False, True, 0.499), "not_used"),
            ((True, False, True, 0.0), "not_used"),
        ]
        for args, want in cases:
            with self.subTest(args=args):
                self.assertEqual(m.unrated_status(*args), want)

    def test_fixed_section(self) -> None:
        statuses = [
            "unresolved",
            "not_used",
            "not_used",
            "used_unnamed",
            "missing",
            "before_request",
        ]
        want = {
            "items": 6,
            "unresolved": 1,
            "before_request": 1,
            "missing": 1,
            "used_unnamed": 1,
            "not_used": 2,
            "silent_sessions": 2,
        }
        self.assertEqual(m.unrated_section(statuses, 2), want)

    def test_empty_section(self) -> None:
        want = {
            "items": 0,
            "unresolved": 0,
            "before_request": 0,
            "missing": 0,
            "used_unnamed": 0,
            "not_used": 0,
            "silent_sessions": 0,
        }
        self.assertEqual(m.unrated_section([], 0), want)


def holdout(provider: str, root: str) -> bool:
    """Apply the split rule of the spec to one session.

    Args:
        provider: The provider name.
        root: The session root.

    Returns:
        True when the session is in the holdout split.
    """
    digest = hashlib.sha256(f"{provider}:{root}".encode()).hexdigest()
    return int(digest[:8], 16) % 5 == 0


class SplitTests(unittest.TestCase):
    """A fixed hash puts about one session in five into holdout."""

    def test_split_follows_the_hash_rule(self) -> None:
        for n in range(200):
            root = f"session-{n}"
            for provider in ("claude", "codex"):
                want = "holdout" if holdout(provider, root) else "dev"
                with self.subTest(provider=provider, root=root):
                    self.assertEqual(m.split_of(provider, root), want)

    def test_about_one_in_five_is_holdout(self) -> None:
        roots = [f"root-{n}" for n in range(1000)]
        held = sum(m.split_of("claude", r) == "holdout" for r in roots)
        self.assertGreaterEqual(held, 150)
        self.assertLessEqual(held, 250)


if __name__ == "__main__":
    unittest.main()
