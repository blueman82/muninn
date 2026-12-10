"""Shared reads of the relevance measure: sessions, words and searches."""

from __future__ import annotations

import hashlib
import json
import shlex
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from tools import relevance_metrics as m
from tools.relevance_select import Freeze, owner_transcript
from tools.relevance_store import Runner

PROVIDERS = ("claude", "codex")
RARE_K = 4
HITS = 10
# A prompt row has no injected-block marker (1) and is no replay (8).
_PLAIN = "e.flags & 9 = 0"
_TOOLS = ("muninn", "muninn.sh")
# First prompts with the same start, in this many sessions or more, are a
# template group. Such runs would control each population number.
TEMPLATE_CHARS = 80
TEMPLATE_SESSIONS = 5
GROUPS = ("other", "template")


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
    roots: Mapping[str, str] = field(default_factory=dict[str, str])
    freeze: Freeze | None = None
    owner: bool = False
    excluded: frozenset[str] = frozenset()
    df: dict[str, int] = field(default_factory=dict[str, int])
    _starts: dict[str, dict[str, str]] = field(
        default_factory=dict[str, dict[str, str]]
    )
    _prompts: dict[str, list[Session]] = field(
        default_factory=dict[str, list[Session]]
    )
    _templates: dict[str, dict[str, str]] = field(
        default_factory=dict[str, dict[str, str]]
    )
    _owned: dict[tuple[str, str], bool] = field(
        default_factory=dict[tuple[str, str], bool]
    )

    @property
    def salt(self) -> str:
        """The salt of the samples. Only a holdout run has one."""
        if self.freeze is None or self.split != "holdout":
            return ""
        return self.freeze.salt

    def keeps(self, provider: str, root: str) -> bool:
        """Tell if a session is in the split and passes the filters.

        With a freeze record, the holdout is each session that starts on a
        day after its date, and ``dev`` leaves those sessions out.

        Args:
            provider: The provider name.
            root: The session root.

        Returns:
            True for a session that the run uses.
        """
        if root in self.excluded:
            return False
        later = (
            self.freeze is not None
            and self.starts(provider).get(root, "")[:10] > self.freeze.date
        )
        if self.split == "holdout" and not later:
            return False
        if self.split == "dev" and (
            later or m.split_of(provider, root) != "dev"
        ):
            return False
        return not self.owner or self._owns(provider, root)

    def _owns(self, provider: str, root: str) -> bool:
        """Tell if a person started a session, from its transcript.

        Args:
            provider: The provider name.
            root: The session root.

        Returns:
            False also for a session with no readable transcript.
        """
        key = (provider, root)
        if key not in self._owned:
            row = self.conn.execute(
                "SELECT root, path FROM source WHERE provider=?"
                " AND session_root=? AND origin='local'"
                " AND thread_class='primary'"
                " ORDER BY thread_id!=session_root, id LIMIT 1",
                key,
            ).fetchone()
            self._owned[key] = (
                row is not None
                and row[0] in self.roots
                and owner_transcript(
                    provider, Path(self.roots[row[0]]) / row[1]
                )
            )
        return self._owned[key]

    def starts(self, provider: str) -> dict[str, str]:
        """Return the start time of each session of a provider.

        Args:
            provider: The provider name.

        Returns:
            The first event time of each session root that has one.
        """
        if provider not in self._starts:
            self._starts[provider] = dict(
                self.conn.execute(
                    "SELECT s.session_root, min(e.ts) FROM event e"
                    " JOIN source s ON s.id=e.source_id WHERE s.provider=?"
                    " AND e.ts IS NOT NULL GROUP BY s.session_root",
                    (provider,),
                ).fetchall()
            )
        return self._starts[provider]

    def templates(self, provider: str) -> dict[str, str]:
        """Return the sessions of the template groups of a provider.

        The split and the filters do not change a group.

        Args:
            provider: The provider name.

        Returns:
            The shared start of the first prompt, for each session root
            that is in a group.
        """
        if provider not in self._templates:
            heads = {
                s.root: s.text[:TEMPLATE_CHARS]
                for s in self._all_prompts(provider)
            }
            counts = Counter(heads.values())
            self._templates[provider] = {
                root: head
                for root, head in heads.items()
                if counts[head] >= TEMPLATE_SESSIONS
            }
        return self._templates[provider]

    def group(self, provider: str, root: str) -> str:
        """Return the group of a session, one of ``GROUPS``.

        Args:
            provider: The provider name.
            root: The session root.

        Returns:
            ``template`` or ``other``.
        """
        return "template" if root in self.templates(provider) else "other"

    def group_counts(
        self, provider: str, roots: Iterable[str], name: str
    ) -> dict[str, int]:
        """Count items by the group of their session.

        Args:
            provider: The provider name.
            roots: The session root of each item.
            name: The end of the two field names.

        Returns:
            ``other_<name>`` and ``template_<name>``.
        """
        found = Counter(self.group(provider, root) for root in roots)
        return {f"{group}_{name}": found[group] for group in GROUPS}

    def echoes(self, session: Session, ref: str) -> bool:
        """Tell if a hit repeats the template prompt of a sibling session.

        Args:
            session: The session of the query.
            ref: The ref of the hit.

        Returns:
            True when a different session of the same group holds the hit
            and its text starts like the group.
        """
        templates = self.templates(session.provider)
        head = templates.get(session.root)
        other = self.session_of(ref)
        if head is None or other is None or other == session.root:
            return False
        if templates.get(other) != head:
            return False
        provider, thread, place = ref.split("@")[0].split(":")
        line, _, part = place.partition(".")
        row = self.conn.execute(
            "SELECT e.text FROM event e JOIN source s ON s.id=e.source_id"
            " WHERE s.provider=? AND s.thread_id=? AND e.line=? AND e.part=?",
            (provider, thread, line, part),
        ).fetchone()
        return row is not None and str(row[0])[:TEMPLATE_CHARS] == head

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
        """Return the first prompt of each primary session that the run uses.

        Args:
            provider: The provider name.

        Returns:
            One entry for each session, in the order of the store.
        """
        return [
            s
            for s in self._all_prompts(provider)
            if self.keeps(provider, s.root)
        ]

    def _all_prompts(self, provider: str) -> list[Session]:
        """Return the first prompt of each primary session.

        Args:
            provider: The provider name.

        Returns:
            One entry for each session, in the order of the store.
        """
        if provider in self._prompts:
            return self._prompts[provider]
        starts = self.starts(provider)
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
            if root in found:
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
        self._prompts[provider] = list(found.values())
        return self._prompts[provider]


def _order(salt: str, ref: object) -> str:
    """Return the sort key of one sample item.

    Args:
        salt: The salt of the run, or an empty text.
        ref: The ref of the item.

    Returns:
        The SHA-256 of the salt and then the ref.
    """
    return hashlib.sha256(f"{salt}{ref}".encode()).hexdigest()


def sample[T](
    items: Iterable[T],
    ref: Callable[[T], str],
    limit: int,
    salt: str = "",
) -> list[T]:
    """Take the items with the smallest SHA-256 of their ref.

    Args:
        items: The items.
        ref: Gives the ref of an item.
        limit: The size of the sample.
        salt: Changes which items the sample takes.

    Returns:
        At most ``limit`` items. The same items give the same sample.
    """
    return sorted(items, key=lambda item: _order(salt, ref(item)))[:limit]


def labelled_first[T](
    items: Iterable[T],
    ref: Callable[[T], object],
    labelled: Callable[[T], bool],
    limit: int,
    salt: str = "",
) -> list[T]:
    """Take the labelled items first, each part by the SHA-256 of its ref.

    Args:
        items: The items.
        ref: Gives the ref of an item. The sort key uses its text.
        labelled: Tells if an item has a label.
        limit: The size of the sample.
        salt: Changes which items the sample takes.

    Returns:
        At most ``limit`` items: the labelled items, then the others.
    """
    return sorted(
        items,
        key=lambda item: (not labelled(item), _order(salt, ref(item))),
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
