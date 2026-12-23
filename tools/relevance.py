"""Measure the relevance of Muninn knowledge and of the recall of chats.

Run ``python3.13 -m tools.relevance`` for the synthetic fixture, or add
``--home DIR`` for a Muninn data folder. The measure works on a copy in
its own temp folder. It prints one JSON line of counts, ratios and IDs.
The ``known_text_search_*`` sections test if a search finds a known text.
They do not measure relevance.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Callable, Generator, Mapping, Sequence
from pathlib import Path
from types import FrameType, FunctionType

from muninn import ingest, store
from muninn.obs_start_ratings import (
    SESSIONS_LIMIT,
    resolve_starts,
    start_blocks,
)
from tools.relevance_context import PROVIDERS, Context
from tools.relevance_knowledge import knowledge_in, start_sections
from tools.relevance_recall import (
    auto_recall,
    known,
    labels,
    opened_after_search,
    pairs,
    rated_labels,
)
from tools.relevance_select import CODEX_OWNER_SOURCE, read_freeze
from tools.relevance_store import (
    STOPPED,
    Runner,
    build_fixture,
    copy_store,
    read_conn,
)

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "relevance"
FIXTURE_ROOTS = ("claude-projects", "codex-sessions")
SPLITS = ("all", "dev", "holdout")
# One home run with this sample size ends in less than 10 minutes on a
# store of 341081 events.
DEFAULT_LIMIT = 200
# The default before a change that made the run slower. A smaller default
# is in the output, because it changes the numbers.
FULL_LIMIT = 200
# A run removes its temp copy when one of these stops it.
STOP_SIGNALS = tuple(
    getattr(signal, name)
    for name in ("SIGINT", "SIGTERM", "SIGHUP")
    if hasattr(signal, name)
)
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
    parser.add_argument("--freeze", type=Path)
    parser.add_argument("--owner", action="store_true")
    parser.add_argument("--exclude-sessions", type=Path)
    return parser.parse_args(argv)


def freeze_problem(args: argparse.Namespace) -> str | None:
    """Find a missing or bad freeze record.

    Args:
        args: The parsed options with ``split`` and ``freeze``.

    Returns:
        A short message, or None when the split has what it needs.
    """
    if args.freeze is None:
        if args.split == "holdout":
            return "the holdout split needs --freeze"
        return None
    try:
        read_freeze(args.freeze)
    except (OSError, ValueError):
        return "the freeze record is missing or bad"
    return None


def problem(args: argparse.Namespace) -> str | None:
    """Find a missing input before the measure starts.

    Args:
        args: The parsed options.

    Returns:
        A short message, or None when each input is there.
    """
    bad = freeze_problem(args)
    if bad is not None:
        return f"relevance: {bad}"
    skip = args.exclude_sessions
    if skip is not None and not skip.is_file():
        return "relevance: the session list is missing"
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
    if args.freeze is not None:
        rest += ["--freeze", str(args.freeze.resolve())]
    if args.owner:
        rest.append("--owner")
    if args.exclude_sessions is not None:
        rest += ["--exclude-sessions", str(args.exclude_sessions.resolve())]
    with tempfile.TemporaryDirectory() as text:
        # The child imports ``muninn`` of the source and ``tools`` of this
        # work copy from its start folder.
        farm = Path(text)
        (farm / "muninn").symlink_to((args.source / "muninn").resolve())
        (farm / "tools").symlink_to(ROOT / "tools")
        return run_child(
            [sys.executable, "-B", "-m", "tools.relevance", *rest], farm
        )


def run_child(argv: Sequence[str], cwd: Path) -> int:
    """Run a child measure and pass each stop signal on to it.

    The parent waits, so the child has the time to remove its temp copy.

    Args:
        argv: The command of the child.
        cwd: Its start folder.

    Returns:
        The exit code of the child.

    Raises:
        subprocess.TimeoutExpired: If the child runs too long.
    """
    children: list[subprocess.Popen[bytes]] = []
    got: list[int] = []

    def forward(number: int, _frame: FrameType | None) -> None:
        got.append(number)
        for child in children:
            child.send_signal(number)

    with on_stop(forward), subprocess.Popen(argv, cwd=cwd) as child:
        children.append(child)
        # A signal can arrive before the list has the child.
        if got:
            child.send_signal(got[0])
        try:
            return child.wait(timeout=SOURCE_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            child.terminate()
            raise


@contextlib.contextmanager
def on_stop(
    handler: Callable[[int, FrameType | None], None],
) -> Generator[None]:
    """Handle each stop signal for the length of a block.

    Python runs a handler only after the current C call ends. So a signal
    waits for one long call, such as a sleep or the copy of the store.

    Args:
        handler: The signal handler.

    Yields:
        Nothing. The old handlers come back after the block.
    """
    old = {number: signal.signal(number, handler) for number in STOP_SIGNALS}
    try:
        yield
    finally:
        for number, before in old.items():
            signal.signal(number, before)


def stop(number: int, _frame: FrameType | None) -> None:
    """End the run, so that each temp folder goes away on the way out.

    Args:
        number: The signal.

    Raises:
        SystemExit: Always.
    """
    # A second signal must not interrupt the removal.
    for other in STOP_SIGNALS:
        signal.signal(other, signal.SIG_IGN)
    STOPPED.append(number)
    raise SystemExit(128 + number)


def cut_sessions(logs: Path, kept: int) -> int:
    """Count the start-block sessions that ``SESSIONS_LIMIT`` removed.

    The count calls a copy of ``start_blocks`` with no limit in its
    globals. So the count keeps the same filter as the measure. The copy
    keeps the defaults, the closure and the name of ``start_blocks``. The
    call changes no module.

    Args:
        logs: The data folder with the call logs.
        kept: The count of sessions that ``start_blocks`` gave.

    Returns:
        The count of sessions with a start block, less ``kept``.
    """
    unlimited = FunctionType(
        start_blocks.__code__,
        {**start_blocks.__globals__, "SESSIONS_LIMIT": sys.maxsize},
        start_blocks.__name__,
        start_blocks.__defaults__,
        start_blocks.__closure__,
    )
    unlimited.__kwdefaults__ = start_blocks.__kwdefaults__
    return len(unlimited(logs)) - kept


def provider_sections(
    ctx: Context, started: list[dict[str, object]]
) -> dict[str, dict[str, object]]:
    """Measure the sections of each provider.

    Args:
        ctx: The measure context.
        started: The start blocks of the call logs.

    Returns:
        The sections of each provider.
    """
    firsts = {
        provider: {s.root: s for s in ctx.first_prompts(provider)}
        for provider in PROVIDERS
    }
    blocks = resolve_starts(ctx.conn, started)["start_blocks"]
    out: dict[str, dict[str, object]] = {
        name: dict(sections)
        for name, sections in start_sections(ctx, blocks, firsts).items()
    }
    for provider in PROVIDERS:
        found = pairs(ctx, provider)
        related = labels(ctx, found)
        rated = rated_labels(ctx, blocks, provider)
        sessions = list(firsts[provider].values())
        out[provider] |= {
            "known_text_search_prompt": known(ctx, provider, "prompt"),
            "known_text_search_reply": known(ctx, provider, "reply"),
            "opened_after_search": opened_after_search(ctx, provider, found),
            "auto_recall_full": auto_recall(ctx, sessions, related, False),
            "auto_recall_rare": auto_recall(ctx, sessions, related, True),
            "rating_labels": {
                name: auto_recall(ctx, sessions, rated, rare, True)
                for name, rare in (("full", False), ("rare", True))
            },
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
    gone = raw / "gone"
    gone.mkdir()
    runner = Runner(home, roots, gone)
    if args.home is None:
        build_fixture(args.fixture, raw, runner)
        shutil.copy(args.fixture / "calls.jsonl", home / "calls.jsonl")
    with read_conn(home) as conn:
        now = conn.execute("SELECT max(ts) FROM event").fetchone()[0]
        freeze = None if args.freeze is None else read_freeze(args.freeze)
        excluded = frozenset[str]()
        if args.exclude_sessions is not None:
            lines = args.exclude_sessions.read_text(encoding="utf-8")
            excluded = frozenset(
                line.strip() for line in lines.splitlines() if line.strip()
            )
        ctx = Context(
            conn,
            runner,
            args.split,
            args.limit,
            str(now or ""),
            roots=roots,
            freeze=freeze,
            owner=args.owner,
            excluded=excluded,
        )
        logs = args.home or home
        started = start_blocks(logs)
        meta = {
            "mode": "fixture" if args.home is None else "home",
            "split": args.split,
            "limit": args.limit,
            "events": conn.execute("SELECT count(*) FROM event").fetchone()[0],
            "knowledge": conn.execute(
                "SELECT count(*) FROM knowledge WHERE state='active'"
            ).fetchone()[0],
            "used_unnamed": "removed",
            "freeze": (
                None
                if freeze is None
                else {"commit": freeze.commit, "date": freeze.date}
            ),
            "owner": args.owner,
            "excluded": len(excluded),
            "codex_owner_source": CODEX_OWNER_SOURCE,
            "start_sessions_limit": SESSIONS_LIMIT,
            "start_sessions_cut": cut_sessions(logs, len(started)),
            "default_limit": DEFAULT_LIMIT,
            "default_limit_reduced": DEFAULT_LIMIT < FULL_LIMIT,
        }
        sections = provider_sections(ctx, started)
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
    with on_stop(stop), tempfile.TemporaryDirectory() as text:
        raw = Path(text)
        (raw / "home").mkdir()
        if args.home is not None:
            try:
                copy_store(
                    store.db_path(args.home), store.db_path(raw / "home")
                )
            except sqlite3.Error:
                print(
                    "relevance: cannot copy the store. It can have a hot"
                    " journal that only a writer can repair.",
                    file=sys.stderr,
                )
                return 2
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
