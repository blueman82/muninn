"""Measure the relevance of Muninn knowledge and of the recall of chats.

Run ``python3.13 -m tools.relevance`` for the synthetic fixture, or add
``--home DIR`` for a Muninn data folder. The measure works on a copy in
its own temp folder. It prints one JSON line of counts, ratios and IDs.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

from muninn import ingest, store
from muninn.obs_start_ratings import resolve_starts, start_blocks
from tools.relevance_context import PROVIDERS, Context
from tools.relevance_knowledge import knowledge_in, start_sections
from tools.relevance_metrics import merge_labels
from tools.relevance_recall import (
    auto_recall,
    known,
    labels,
    opened_after_search,
    pairs,
    rated_labels,
)
from tools.relevance_store import Runner, build_fixture, copy_store, read_conn

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "relevance"
FIXTURE_ROOTS = ("claude-projects", "codex-sessions")
SPLITS = ("all", "dev", "holdout")
# One home run with this sample size ends in less than 10 minutes on a
# store of 341081 events.
DEFAULT_LIMIT = 200
# A source run can take as long as the measure itself.
SOURCE_TIMEOUT_S = 3600


def parse(argv: Sequence[str] | None) -> argparse.Namespace:
    """Read the options of the measure.

    Args:
        argv: The arguments, or None for ``sys.argv``.

    Returns:
        The parsed options.
    """
    parser = argparse.ArgumentParser(prog="tools.relevance")
    parser.add_argument("--home", type=Path)
    parser.add_argument("--fixture", type=Path, default=FIXTURE)
    parser.add_argument("--roots")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--split", choices=SPLITS, default="all")
    parser.add_argument("--source", type=Path)
    return parser.parse_args(argv)


def problem(args: argparse.Namespace) -> str | None:
    """Find a missing input before the measure starts.

    Args:
        args: The parsed options.

    Returns:
        A short message, or None when each input is there.
    """
    if args.source is not None and not (args.source / "muninn").is_dir():
        return "relevance: the source folder has no muninn package"
    if args.home is not None:
        if not store.db_path(args.home).is_file():
            return "relevance: the data folder has no muninn.sqlite"
    elif not (args.fixture / "cases.json").is_file():
        return "relevance: the fixture folder is missing"
    return None


def from_source(args: argparse.Namespace) -> int:
    """Run the measure again with the package of a different tree.

    Args:
        args: The parsed options with ``source``.

    Returns:
        The exit code of the measure.
    """
    rest = ["--split", args.split, "--limit", str(args.limit)]
    if args.home is not None:
        rest += ["--home", str(args.home.resolve())]
    else:
        rest += ["--fixture", str(args.fixture.resolve())]
    if args.roots is not None:
        rest += ["--roots", args.roots]
    with tempfile.TemporaryDirectory() as text:
        # The child imports ``muninn`` of the source and ``tools`` of this
        # work copy from its start folder.
        farm = Path(text)
        (farm / "muninn").symlink_to((args.source / "muninn").resolve())
        (farm / "tools").symlink_to(ROOT / "tools")
        done = subprocess.run(
            [sys.executable, "-B", "-m", "tools.relevance", *rest],
            cwd=farm,
            timeout=SOURCE_TIMEOUT_S,
            check=False,
        )
    return done.returncode


def provider_sections(
    ctx: Context, logs: Path
) -> dict[str, dict[str, dict[str, float]]]:
    """Measure the sections of each provider.

    Args:
        ctx: The measure context.
        logs: The data folder with the call logs.

    Returns:
        The sections of each provider.
    """
    firsts = {
        provider: {s.root: s for s in ctx.first_prompts(provider)}
        for provider in PROVIDERS
    }
    blocks = resolve_starts(ctx.conn, start_blocks(logs))["start_blocks"]
    out = start_sections(ctx, blocks, firsts)
    for provider in PROVIDERS:
        found = pairs(ctx, provider)
        related = merge_labels(
            labels(ctx, found), rated_labels(ctx, blocks, provider)
        )
        sessions = list(firsts[provider].values())
        out[provider] |= {
            "known_prompt": known(ctx, provider, "prompt"),
            "known_reply": known(ctx, provider, "reply"),
            "opened_after_search": opened_after_search(ctx, found),
            "auto_recall_full": auto_recall(ctx, sessions, related, False),
            "auto_recall_rare": auto_recall(ctx, sessions, related, True),
        }
    return out


def measure(
    args: argparse.Namespace, raw: Path, roots: Mapping[str, str]
) -> dict[str, object]:
    """Prepare the temp store and measure it.

    Args:
        args: The parsed options.
        raw: The temp folder of the measure.
        roots: The transcript roots.

    Returns:
        The output object.
    """
    home = raw / "home"
    home.mkdir()
    gone = raw / "gone"
    gone.mkdir()
    if args.home is not None:
        copy_store(store.db_path(args.home), store.db_path(home))
    runner = Runner(home, roots, gone)
    if args.home is None:
        build_fixture(args.fixture, raw, runner)
        shutil.copy(args.fixture / "calls.jsonl", home / "calls.jsonl")
    with read_conn(home) as conn:
        now = conn.execute("SELECT max(ts) FROM event").fetchone()[0]
        ctx = Context(conn, runner, args.split, args.limit, str(now or ""))
        meta = {
            "mode": "fixture" if args.home is None else "home",
            "split": args.split,
            "limit": args.limit,
            "events": conn.execute("SELECT count(*) FROM event").fetchone()[0],
            "knowledge": conn.execute(
                "SELECT count(*) FROM knowledge WHERE state='active'"
            ).fetchone()[0],
        }
        sections = provider_sections(ctx, args.home or home)
        return {
            "meta": meta,
            "knowledge_in": knowledge_in(conn, roots),
            **sections,
        }


def main(argv: Sequence[str] | None = None) -> int:
    """Run the measure and print its JSON line.

    Args:
        argv: The arguments, or None for ``sys.argv``.

    Returns:
        0 after a measure, 2 for a missing input.
    """
    args = parse(argv)
    missing = problem(args)
    if missing is not None:
        print(missing, file=sys.stderr)
        return 2
    if args.source is not None:
        return from_source(args)
    with tempfile.TemporaryDirectory() as text:
        raw = Path(text)
        if args.home is not None:
            roots = (
                json.loads(args.roots)
                if args.roots is not None
                else {
                    name: str(path)
                    for name, path in ingest.default_roots(
                        {"HOME": os.environ.get("HOME", "")}
                    ).items()
                }
            )
        else:
            roots = {}
            for name in FIXTURE_ROOTS:
                target = raw / "roots" / name
                shutil.copytree(args.fixture / name, target)
                roots[name] = str(target)
        try:
            out = measure(args, raw, roots)
        finally:
            with contextlib.suppress(OSError):
                os.chdir(ROOT)
    print(json.dumps(out, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
