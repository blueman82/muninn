"""The formulas of the relevance measure.

Each function is pure. It reads no file, no store and no environment.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Iterable, Mapping, Sequence

from muninn.query import STOPWORDS

# The first start block with the rating request "Rate in the reply using
# it" came at this time (30 November 2026, 20:11 UTC).
RATE_REQUEST_AT = 1796069460
RATINGS = ("useful", "noise", "uncertain", "unassessed")
FAULTS = (
    "evidence_not_live",
    "line_missing",
    "line_changed",
    "excerpt_missing",
    "claim_unsupported",
)
UNRATED = ("unresolved", "before_request", "missing", "no_data")
# A claim is supported when its cited texts hold this share of its words.
SUPPORT_SHARE = 0.5
# Each bound is one-sided with this chance to be wrong.
ALPHA = 0.05
_WORD = re.compile(r"\w+")


def ratio(part: float, whole: float) -> float:
    """Return a share with three decimals.

    Args:
        part: The counted part.
        whole: The whole.

    Returns:
        ``part / whole`` rounded to three decimals, or 0 for a zero whole.
    """
    return round(part / whole, 3) if whole else 0


def rank(hits: Sequence[str], relevant: Iterable[str]) -> int:
    """Return the position of the first relevant hit.

    Args:
        hits: The hit IDs in their order.
        relevant: The IDs that fit the case.

    Returns:
        The position from 1, or 0 when no relevant hit is in the list.
    """
    wanted = set(relevant)
    for index, hit in enumerate(hits, start=1):
        if hit in wanted:
            return index
    return 0


def rank_section(
    ranks: Sequence[int], cutoffs: Sequence[int]
) -> dict[str, float]:
    """Summarize the ranks of a set of cases.

    Args:
        ranks: The rank of each case, 0 for not found.
        cutoffs: The K values of the ``found_at_K`` counts.

    Returns:
        ``cases``, ``found_at_K`` for each K and ``mrr``.
    """
    out: dict[str, float] = {"cases": len(ranks)}
    for cutoff in cutoffs:
        out[f"found_at_{cutoff}"] = sum(0 < r <= cutoff for r in ranks)
    inverse = sum(1 / r for r in ranks if r > 0)
    out["mrr"] = ratio(inverse, len(ranks))
    return out


def noise_at(
    cases: Iterable[tuple[Sequence[str], Iterable[str]]], k: int
) -> int:
    """Count the noise items in the first hits of each case.

    Args:
        cases: Pairs of a hit list and a set of noise IDs.
        k: The count of first hits to read.

    Returns:
        The sum of noise items in the first ``k`` hits of all cases.
    """
    total = 0
    for hits, noise in cases:
        wanted = set(noise)
        total += sum(hit in wanted for hit in hits[:k])
    return total


def ratings_section(sessions: int, ratings: Sequence[str]) -> dict[str, float]:
    """Count the ratings of start-block items.

    Args:
        sessions: The count of rated sessions.
        ratings: One rating of ``RATINGS`` for each item.

    Returns:
        ``sessions``, a count for each rating and ``precision``, which is
        ``useful`` over ``useful`` plus ``noise``.
    """
    out: dict[str, float] = {"sessions": sessions}
    for name in RATINGS:
        out[name] = ratings.count(name)
    out["precision"] = ratio(out["useful"], out["useful"] + out["noise"])
    return out


def _cdf(count: int, total: int, p: float) -> float:
    """Return the chance of ``count`` successes or fewer.

    Args:
        count: The count of successes.
        total: The count of trials.
        p: The chance of one success, between 0 and 1.

    Returns:
        The binomial distribution function.
    """
    # Logs keep the terms of a large total inside the float range.
    return sum(
        math.exp(
            math.lgamma(total + 1)
            - math.lgamma(i + 1)
            - math.lgamma(total - i + 1)
            + i * math.log(p)
            + (total - i) * math.log1p(-p)
        )
        for i in range(count + 1)
    )


def _upper(count: int, total: int) -> float:
    """Return the Clopper-Pearson maximum bound with no rounding.

    Args:
        count: The count of successes.
        total: The count of trials, more than 0.

    Returns:
        The chance at which ``count`` or fewer has the chance ``ALPHA``.
    """
    if count >= total:
        return 1.0
    low, high = 0.0, 1.0
    for _ in range(40):
        middle = (low + high) / 2
        if _cdf(count, total, middle) > ALPHA:
            low = middle
        else:
            high = middle
    return high


def upper_bound(count: int, total: int) -> float | None:
    """Return the one-sided 95 percent maximum bound of a share.

    Args:
        count: The counted part.
        total: The whole.

    Returns:
        The Clopper-Pearson bound with three decimals, or None for a zero
        whole.
    """
    return round(_upper(count, total), 3) if total else None


def lower_bound(count: int, total: int) -> float | None:
    """Return the one-sided 95 percent lower bound of a share.

    Args:
        count: The counted part.
        total: The whole.

    Returns:
        The Clopper-Pearson bound with three decimals, or None for a zero
        whole.
    """
    return round(1 - _upper(total - count, total), 3) if total else None


def auto_recall_section(
    labelled: Sequence[bool | None],
    unlabelled: Sequence[bool],
    unreachable: int = 0,
    echo: int = 0,
) -> dict[str, float | None]:
    """Count the top hits of a recall-on method.

    A silent case lowers the coverage and does not change the risk.

    Args:
        labelled: For each labelled case, True for a related top hit,
            False for a different top hit and None for no hit.
        unlabelled: For each unlabelled case, True for a hit.
        unreachable: The count of labelled cases that no method can find.
        echo: The count of cases whose hit is an echo.

    Returns:
        ``cases``, ``unreachable``, ``unlabelled``, ``top1_relevant``,
        ``top1_noise``, ``silent``, ``no_data``, ``echo``, ``risk``,
        ``risk_upper``, ``coverage`` and ``coverage_lower``. A ratio and
        its bound are None for a zero divisor.
    """
    good = sum(found is True for found in labelled)
    bad = sum(found is False for found in labelled)
    shown, cases = good + bad, len(labelled)
    return {
        "cases": cases,
        "unreachable": unreachable,
        "unlabelled": len(unlabelled),
        "top1_relevant": good,
        "top1_noise": bad,
        "silent": sum(found is None for found in labelled),
        "no_data": sum(unlabelled),
        "echo": echo,
        "risk": ratio(bad, shown) if shown else None,
        "risk_upper": upper_bound(bad, shown),
        "coverage": ratio(shown, cases) if cases else None,
        "coverage_lower": lower_bound(shown, cases),
    }


def knowledge_in_section(
    checks: Iterable[tuple[str, str]],
) -> dict[str, object]:
    """Count the status of each knowledge item.

    Args:
        checks: Pairs of a knowledge ID and its status, ``ok`` or one of
            ``FAULTS``.

    Returns:
        ``cases``, ``ok``, a count for each fault and ``failures``, the
        sorted IDs of the items that are not ``ok``.
    """
    pairs = list(checks)
    out: dict[str, object] = {
        "cases": len(pairs),
        "ok": sum(status == "ok" for _, status in pairs),
    }
    for fault in FAULTS:
        out[fault] = sum(status == fault for _, status in pairs)
    out["failures"] = sorted(
        ident for ident, status in pairs if status != "ok"
    )
    return out


def support_words(text: str) -> list[str]:
    """Return the measured words of a text in their order.

    Args:
        text: Any text.

    Returns:
        The lower-case words of three characters or more that are not
        stopwords.
    """
    return [
        word
        for word in _WORD.findall(text.lower())
        if len(word) >= 3 and word not in STOPWORDS
    ]


def support_share(claim: str, cited: Sequence[str]) -> float:
    """Return the share of the claim words that a cited text holds.

    Args:
        claim: The claim text.
        cited: The cited texts.

    Returns:
        The share with three decimals, or 0 for a claim with no words.
    """
    words = set(support_words(claim))
    held: set[str] = set()
    for text in cited:
        held.update(support_words(text))
    return ratio(len(words & held), len(words))


def rare_words(text: str, df: Mapping[str, int], k: int) -> list[str]:
    """Return the rarest known words of a text.

    Args:
        text: The text.
        df: The count of events that hold each word.
        k: The count of words to give.

    Returns:
        At most ``k`` words, sorted by frequency and then by their first
        position. A word with no frequency is left out.
    """
    first = list(dict.fromkeys(support_words(text)))
    known = [word for word in first if df.get(word, 0) > 0]
    known.sort(key=lambda word: (df[word], first.index(word)))
    return known[:k]


def split_of(provider: str, session_root: str) -> str:
    """Return the split of one session.

    Args:
        provider: The provider name.
        session_root: The session root.

    Returns:
        ``holdout`` for about one session in five, else ``dev``.
    """
    key = f"{provider}:{session_root}".encode()
    digest = hashlib.sha256(key).hexdigest()
    return "holdout" if int(digest[:8], 16) % 5 == 0 else "dev"


def unrated_status(resolved: bool, before_request: bool, present: bool) -> str:
    """Return the status of one start-block item with no rating.

    Args:
        resolved: The store has the session of the block.
        before_request: The block came before ``RATE_REQUEST_AT``.
        present: The store has an active item with that ID.

    Returns:
        ``unresolved``, ``before_request``, ``missing`` or ``no_data``, by
        the first check that matches.
    """
    if not resolved:
        return "unresolved"
    if before_request:
        return "before_request"
    if not present:
        return "missing"
    return "no_data"


def unrated_section(
    statuses: Sequence[str], silent_sessions: int
) -> dict[str, float]:
    """Count the statuses of the start-block items with no rating.

    Args:
        statuses: One result of ``unrated_status`` for each item.
        silent_sessions: The count of sessions with no rating line.

    Returns:
        ``items``, a count for each status and ``silent_sessions``.
    """
    out: dict[str, float] = {"items": len(statuses)}
    for name in UNRATED:
        out[name] = statuses.count(name)
    out["silent_sessions"] = silent_sessions
    return out


def rating_labels(
    cases: Iterable[tuple[str, set[str]]], cited: Mapping[str, set[str]]
) -> dict[str, set[str]]:
    """Map each rated session to the sessions that its useful items cite.

    Args:
        cases: Pairs of a session root and the IDs that it rated useful.
        cited: The cited session roots of each knowledge ID.

    Returns:
        The related roots of each session root, without the root itself.
        A root with no related root gets no key.
    """
    out: dict[str, set[str]] = {}
    for root, useful in cases:
        related = set[str]().union(*(cited.get(i, set()) for i in useful))
        related.discard(root)
        if related:
            out[root] = out.get(root, set()) | related
    return out


def merge_labels(
    first: Mapping[str, set[str]], second: Mapping[str, set[str]]
) -> dict[str, set[str]]:
    """Join two label maps key by key.

    Args:
        first: The related roots of each session root.
        second: More related roots of each session root.

    Returns:
        The union of the two sets of each key.
    """
    return {
        key: first.get(key, set()) | second.get(key, set())
        for key in first.keys() | second.keys()
    }
