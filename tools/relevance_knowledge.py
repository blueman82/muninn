"""Knowledge sections of the relevance measure: in, out and unrated."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from muninn.obs_sessions import indexed_sessions
from muninn.obs_start_ratings import resolve_starts, start_blocks
from tools import relevance_metrics as m
from tools.relevance_context import Context, Session

type Row = sqlite3.Row
type Check = Callable[[Row], bool]

REPLAY_K = 4


class Cited:
    """Read the transcript lines and event texts that knowledge cites."""

    def __init__(
        self, conn: sqlite3.Connection, roots: Mapping[str, str]
    ) -> None:
        """Keep the store and the transcript roots.

        Args:
            conn: The read connection of the temp store.
            roots: The transcript roots by name.
        """
        self.conn = conn
        self.roots = roots
        self.files: dict[tuple[str, str], list[bytes] | None] = {}

    def lines(self, provider: str, thread: str) -> list[bytes] | None:
        """Return the lines of the transcript of a thread.

        Args:
            provider: The provider name.
            thread: The thread ID.

        Returns:
            The lines without their end, or None for no readable file.
        """
        key = (provider, thread)
        if key not in self.files:
            row = self.conn.execute(
                "SELECT root, path FROM source WHERE provider=?"
                " AND thread_id=? AND origin='local' LIMIT 1",
                key,
            ).fetchone()
            found: list[bytes] | None = None
            if row is not None and row[0] in self.roots:
                try:
                    data = (Path(self.roots[row[0]]) / row[1]).read_bytes()
                except OSError:
                    data = None
                if data is not None:
                    found = [line.rstrip(b"\r") for line in data.split(b"\n")]
            self.files[key] = found
        return self.files[key]

    def line(self, row: Row) -> bytes | None:
        """Return the cited transcript line of an evidence row.

        Args:
            row: The evidence row.

        Returns:
            The line, or None when the file has no such line.
        """
        found = self.lines(row["provider"], row["thread_id"])
        index = int(row["line"])
        if found is None or not 0 < index <= len(found):
            return None
        return found[index - 1]

    def event(self, row: Row) -> str | None:
        """Return the event text of the cited line and part.

        Args:
            row: The evidence row.

        Returns:
            The text, or None when the store has no such event.
        """
        found = self.conn.execute(
            "SELECT e.text FROM event e JOIN source s ON s.id=e.source_id"
            " WHERE s.provider=? AND s.thread_id=? AND e.line=? AND e.part=?",
            (row["provider"], row["thread_id"], row["line"], row["part"]),
        ).fetchone()
        return None if found is None else str(found[0])

    def text(self, row: Row) -> str:
        """Return the cited text of an evidence row.

        Args:
            row: The evidence row.

        Returns:
            The excerpt, or the selected event text for no excerpt.
        """
        if row["excerpt"]:
            return str(row["excerpt"])
        event = self.event(row) or ""
        selector = cast("dict[str, Any]", json.loads(row["selector_json"]))
        start, end = selector.get("start"), selector.get("end")
        return event[start:end] if isinstance(start, int) else event

    def status(self, ident: str, revision: int) -> str:
        """Check one knowledge item against what it cites.

        Args:
            ident: The knowledge ID.
            revision: Its current revision.

        Returns:
            ``ok`` or the first bad status of ``m.FAULTS``.
        """
        rows = self.conn.execute(
            "SELECT s.claim_key, e.* FROM knowledge_support s"
            " LEFT JOIN review_evidence e ON e.id=s.evidence_id"
            " WHERE s.knowledge_id=? AND s.revision=?",
            (ident, revision),
        ).fetchall()

        def changed(row: Row) -> bool:
            line = self.line(row)
            digest = hashlib.sha256(line or b"").hexdigest()
            return digest != row["line_sha256"]

        def missing(row: Row) -> bool:
            return self.text(row) not in (self.event(row) or "")

        checks: list[tuple[str, Check]] = [
            ("evidence_not_live", lambda row: row["state"] != "live"),
            ("line_missing", lambda row: self.line(row) is None),
            ("line_changed", changed),
            ("excerpt_missing", missing),
        ]
        for name, bad in checks:
            if any(bad(row) for row in rows):
                return name
        for key, claim in self.conn.execute(
            "SELECT claim_key, text FROM knowledge_claim WHERE knowledge_id=?"
            " AND revision=? AND text IS NOT NULL",
            (ident, revision),
        ):
            cited = [self.text(row) for row in rows if row["claim_key"] == key]
            if m.support_share(str(claim), cited) < m.USED_SHARE:
                return "claim_unsupported"
        return "ok"


def knowledge_in(
    conn: sqlite3.Connection, roots: Mapping[str, str]
) -> dict[str, object]:
    """Check each active local knowledge item against what it cites.

    Imported items cite the transcripts of a different computer, so the
    check leaves them out.

    Args:
        conn: The read connection of the temp store.
        roots: The transcript roots by name.

    Returns:
        The ``knowledge_in`` section.
    """
    cited = Cited(conn, roots)
    items = conn.execute(
        "SELECT id, current_revision FROM knowledge WHERE state='active'"
        " AND instr(id,'@')=0 ORDER BY id"
    ).fetchall()
    return m.knowledge_in_section(
        (str(ident), cited.status(str(ident), int(rev)))
        for ident, rev in items
    )


def item_text(conn: sqlite3.Connection, ident: str) -> str | None:
    """Return the claim text of an active knowledge item.

    Args:
        conn: The read connection.
        ident: The knowledge ID.

    Returns:
        The claims of the current revision, or None for no active item.
    """
    row = conn.execute(
        "SELECT group_concat(c.text, ' ') FROM knowledge k"
        " JOIN knowledge_claim c ON c.knowledge_id=k.id"
        " AND c.revision=k.current_revision"
        " WHERE k.id=? AND k.state='active'",
        (ident,),
    ).fetchone()
    return None if row is None or row[0] is None else str(row[0])


def replies(conn: sqlite3.Connection, provider: str, root: str) -> list[str]:
    """Return the assistant replies of a session, as the ratings read them.

    Args:
        conn: The read connection.
        provider: The provider name.
        root: The session root.

    Returns:
        The reply texts.
    """
    return [
        str(row[0])
        for row in conn.execute(
            "SELECT e.text FROM event e JOIN source s ON s.id=e.source_id"
            " WHERE s.provider=? AND s.origin='local' AND s.session_root=?"
            " AND e.kind='reply'"
            " AND s.thread_class IN ('primary','subagent')",
            (provider, root),
        )
    ]


def _ids(answer: Mapping[str, Any], *keys: str) -> list[str]:
    """Return the knowledge IDs of the lists of an answer.

    Args:
        answer: A ``know`` answer.
        *keys: The names of the lists.

    Returns:
        The IDs in their order.
    """
    return [
        str(entry["id"])
        for key in keys
        for entry in cast("list[dict[str, Any]]", answer.get(key) or [])
    ]


def _replays(
    ctx: Context, cases: Sequence[tuple[Session, set[str], set[str]]]
) -> dict[str, dict[str, float]]:
    """Replay the useful ratings through ``know search`` and ``know context``.

    Args:
        ctx: The measure context.
        cases: The first prompt, the useful IDs and the noise IDs of each
            rated session.

    Returns:
        The two replay sections.
    """
    found: dict[str, list[tuple[list[str], set[str], set[str]]]] = {
        "know_search_replay": [],
        "know_context_replay": [],
    }
    for session, useful, noise in cases:
        words = ctx.rare(session.text)
        search = ctx.runner.run(["know", "search", "--", words], session.cwd)
        context = ctx.runner.run(
            ["know", "context", "--task", words], session.cwd
        )
        hits = _ids(search, "knowledge") if words else []
        found["know_search_replay"].append((hits, useful, noise))
        listed = _ids(context, "notes", "guides") if words else []
        found["know_context_replay"].append((listed, useful, noise))
    return {
        name: m.rank_section(
            [m.rank(hits, useful) for hits, useful, _ in parts], (1, 3)
        )
        | {
            "noise_at_3": m.noise_at(
                [(hits, noise) for hits, _, noise in parts], 3
            )
        }
        for name, parts in found.items()
    }


def start_sections(
    ctx: Context, logs: Path, firsts: Mapping[str, Mapping[str, Session]]
) -> dict[str, dict[str, dict[str, float]]]:
    """Measure the start blocks of the call log, for each provider.

    Args:
        ctx: The measure context.
        logs: The data folder with the call logs. The call reads it only.
        firsts: The first prompt of each session root, by provider.

    Returns:
        ``start_ratings``, the two replays and ``unrated`` of each provider.
    """
    index = indexed_sessions(ctx.conn)
    blocks = resolve_starts(ctx.conn, start_blocks(logs))["start_blocks"]
    rated: dict[str, list[str]] = {name: [] for name in firsts}
    sessions = dict.fromkeys(firsts, 0)
    statuses: dict[str, list[str]] = {name: [] for name in firsts}
    silent = dict.fromkeys(firsts, 0)
    cases: dict[str, list[tuple[Session, set[str], set[str]]]] = {
        name: [] for name in firsts
    }
    for block in cast("list[dict[str, Any]]", blocks):
        provider = str(block["provider"])
        if provider not in firsts:
            continue
        resolved = block["session_status"] == "indexed"
        roots = index.get((provider, str(block["session"])), set[str]())
        root = next(iter(roots)) if resolved else ""
        if (not resolved and ctx.split != "all") or (
            resolved and not ctx.keeps(provider, root)
        ):
            continue
        items = cast("list[dict[str, Any]]", block["items"])
        marks = [str(item["assessment"]["rating"]) for item in items]
        before = float(block["at"]) < m.RATE_REQUEST_AT
        texts = replies(ctx.conn, provider, root) if resolved else []
        for item, mark in zip(items, marks, strict=True):
            if mark != "unassessed":
                continue
            text = item_text(ctx.conn, str(item["id"]))
            share = m.support_share(text, texts) if text else 0.0
            status = m.unrated_status(
                resolved, before, text is not None, share
            )
            statuses[provider].append(status)
        if not resolved:
            continue
        sessions[provider] += 1
        rated[provider].extend(marks)
        if not before and set(marks) == {"unassessed"}:
            silent[provider] += 1
        useful = {
            str(i["id"])
            for i, r in zip(items, marks, strict=True)
            if r == "useful"
        }
        noise = {
            str(i["id"])
            for i, r in zip(items, marks, strict=True)
            if r == "noise"
        }
        first = firsts[provider].get(root)
        if useful and first is not None:
            cases[provider].append((first, useful, noise))
    return {
        name: {
            "start_ratings": m.ratings_section(sessions[name], rated[name]),
            **_replays(ctx, cases[name]),
            "unrated": m.unrated_section(statuses[name], silent[name]),
        }
        for name in firsts
    }
