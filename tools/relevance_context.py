"""Shared reads of the relevance measure: sessions, words and searches."""

from __future__ import annotations

import hashlib
import json
import shlex
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from tools import relevance_metrics as m
from tools.relevance_store import Runner

PROVIDERS = ("claude", "codex")
RARE_K = 4
HITS = 10
# A prompt row has no injected-block marker (1) and is no replay (8).
_PLAIN = "e.flags & 9 = 0"
_TOOLS = ("muninn", "muninn.sh")


@dataclass(frozen=True)
class Session:
    """The first prompt of one primary session."""

    provider: str
    root: str
    thread: str
    ref: str
    cwd: str
    start: str
    text: str


@dataclass
class Context:
    """The store, the CLI runner and the choices of one measure run."""

    conn: sqlite3.Connection
    runner: Runner
    split: str
    limit: int
    now: str
    df: dict[str, int] = field(default_factory=dict[str, int])

    def keeps(self, provider: str, root: str) -> bool:
        """Tell if a session is in the chosen split.

        Args:
            provider: The provider name.
            root: The session root.

        Returns:
            True for the split ``all`` or a session of the chosen part.
        """
        return self.split == "all" or m.split_of(provider, root) == self.split

    def rare(self, text: str) -> str:
        """Return the rare words of a text as one query.

        Args:
            text: The text.

        Returns:
            At most four words, joined by spaces.
        """
        for word in m.support_words(text):
            if word not in self.df:
                row = self.conn.execute(
                    "SELECT count(*) FROM event_fts WHERE event_fts MATCH ?",
                    ('"' + word.replace('"', "") + '"',),
                ).fetchone()
                self.df[word] = int(row[0])
        return " ".join(m.rare_words(text, self.df, RARE_K))

    def hits(self, words: str, cwd: str, *flags: str) -> list[dict[str, Any]]:
        """Run ``muninn search`` and return its event hits.

        Args:
            words: The query.
            cwd: The folder of the search.
            *flags: More options of ``search``.

        Returns:
            The hits, in their order. No words give no hits.
        """
        if not words.strip():
            return []
        # A query can start with a dash, so it comes after ``--``.
        out = self.runner.run(["search", *flags, "--", words], cwd)
        return cast("list[dict[str, Any]]", out.get("hits", []))

    def search(self, words: str, cwd: str, *flags: str) -> list[str]:
        """Run ``muninn search`` and return the hit refs.

        Args:
            words: The query.
            cwd: The folder of the search.
            *flags: More options of ``search``.

        Returns:
            The refs of the hits, in their order.
        """
        return [str(hit["ref"]) for hit in self.hits(words, cwd, *flags)]

    def session_of(self, ref: str) -> str | None:
        """Return the session root of the thread of a ref.

        Args:
            ref: ``provider:thread_id:line.part``.

        Returns:
            The session root, or None for an unknown thread.
        """
        provider, thread, _ = [*ref.split("@")[0].split(":"), "", ""][:3]
        row = self.conn.execute(
            "SELECT session_root FROM source WHERE provider=? AND thread_id=?"
            " LIMIT 1",
            (provider, thread),
        ).fetchone()
        return None if row is None else str(row[0])

    def first_prompts(self, provider: str) -> list[Session]:
        """Return the first prompt of each primary session in the split.

        Args:
            provider: The provider name.

        Returns:
            One entry for each session, in the order of the store.
        """
        starts = dict(
            self.conn.execute(
                "SELECT s.session_root, min(e.ts) FROM event e JOIN source s"
                " ON s.id=e.source_id WHERE s.provider=? AND e.ts IS NOT NULL"
                " GROUP BY s.session_root",
                (provider,),
            ).fetchall()
        )
        found: dict[str, Session] = {}
        for row in self.conn.execute(
            "SELECT s.session_root, s.thread_id, e.line, e.part, e.cwd,"
            " e.text FROM event e JOIN source s ON s.id=e.source_id"
            " WHERE s.provider=? AND s.thread_class='primary'"
            f" AND s.origin='local' AND e.kind='prompt' AND {_PLAIN}"
            " ORDER BY s.id, e.ts, e.line, e.part",
            (provider,),
        ):
            root = str(row[0])
            if root in found or not self.keeps(provider, root):
                continue
            found[root] = Session(
                provider=provider,
                root=root,
                thread=str(row[1]),
                ref=f"{provider}:{row[1]}:{row[2]}.{row[3]}",
                cwd=str(row[4] or "/"),
                start=str(starts.get(root) or ""),
                text=str(row[5]),
            )
        return list(found.values())


def sample[T](
    items: Iterable[T], ref: Callable[[T], str], limit: int
) -> list[T]:
    """Take the items with the smallest SHA-256 of their ref.

    Args:
        items: The items.
        ref: Gives the ref of an item.
        limit: The size of the sample.

    Returns:
        At most ``limit`` items. The same items give the same sample.
    """
    return sorted(
        items, key=lambda item: hashlib.sha256(ref(item).encode()).hexdigest()
    )[:limit]


def labelled_first[T](
    items: Iterable[T],
    ref: Callable[[T], object],
    labelled: Callable[[T], bool],
    limit: int,
) -> list[T]:
    """Take the labelled items first, each part by the SHA-256 of its ref.

    Args:
        items: The items.
        ref: Gives the ref of an item. The sort key uses its text.
        labelled: Tells if an item has a label.
        limit: The size of the sample.

    Returns:
        At most ``limit`` items: the labelled items, then the others.
    """
    return sorted(
        items,
        key=lambda item: (
            not labelled(item),
            hashlib.sha256(str(ref(item)).encode()).hexdigest(),
        ),
    )[:limit]


def same_line(hits: Sequence[str], wanted: str) -> list[str]:
    """Cut the hit refs to the precision of a wanted ref.

    Args:
        hits: The hit refs.
        wanted: A ref, with or without its ``.part``.

    Returns:
        The hits without ``.part`` when the wanted ref has none.
    """
    if "." in wanted.rsplit(":", 1)[-1]:
        return list(hits)
    return [hit.rsplit(".", 1)[0] for hit in hits]


def commands(text: str) -> list[list[str]]:
    """Return the ``muninn`` commands of a stored tool call.

    Args:
        text: The event text, ``NAME: {json input}``.

    Returns:
        The arguments after ``muninn`` of each command in the call.
    """
    body = text.partition(": ")[2]
    try:
        data = json.loads(body)
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []
    entry = cast("dict[str, object]", data)
    line = entry.get("command", entry.get("cmd"))
    if isinstance(line, list):
        line = cast("list[object]", line)[-1] if line else ""
    if not isinstance(line, str):
        return []
    try:
        words = shlex.split(line)
    except ValueError:
        return []
    found: list[list[str]] = []
    start = None
    for index, word in enumerate([*words, "&&"]):
        if word in ("&&", "||", ";", "|"):
            if start is not None:
                found.append(words[start:index])
            start = None
        elif start is None and word.rsplit("/", 1)[-1] in _TOOLS:
            start = index + 1
    return found
