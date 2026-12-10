"""Run live headless Claude sessions on a copy of a Muninn store.

Run ``python3.13 -m tools.relevance_live --home DIR``. Each session gets
the first prompt of an earlier session, the Muninn hooks of this work copy
and only the read commands of ``muninn``. The tool counts if the model
searched and opened the earlier text that the original session opened.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from muninn import ingest, store
from tools.relevance import ROOT, SPLITS, freeze_problem
from tools.relevance_context import (
    HITS,
    PROVIDERS,
    Context,
    Session,
    labelled_first,
)
from tools.relevance_recall import (
    opened_refs,
    pairs,
    search_args,
    top_hit,
)
from tools.relevance_select import read_freeze
from tools.relevance_store import Runner, copy_store, read_conn

MODEL = "opus"
EFFORT = "medium"
MODES = ("advisory", "recall_on")
ALLOWED = (
    "Bash(muninn search:*),Bash(muninn open:*),"
    "Bash(muninn know search:*),Bash(muninn know context:*)"
)
FIELDS = (
    "cases",
    "searched",
    "opened",
    "labelled",
    "model_found",
    "code_found",
    "code_rare_found",
)
VERSION_TIMEOUT_S = 60


@dataclass(frozen=True)
class Item:
    """One first prompt and the refs that its original session opened."""

    session: Session
    related: frozenset[str]


def parse(argv: Sequence[str] | None) -> argparse.Namespace:
    """Read the options of the live tool.

    Args:
        argv: The arguments, or None for ``sys.argv``.

    Returns:
        The parsed options.
    """
    parser = argparse.ArgumentParser(prog="tools.relevance_live")
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--roots")
    parser.add_argument("--split", choices=SPLITS, default="all")
    parser.add_argument("--source", type=Path)
    parser.add_argument("--freeze", type=Path)
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--claude-bin", default="claude")
    parser.add_argument("--mode", choices=MODES, default="advisory")
    parser.add_argument("--timeout", type=int, default=300)
    return parser.parse_args(argv)


def line_of(ref: str) -> str:
    """Return a ref without its part and its origin.

    Args:
        ref: A ref such as ``provider:thread:line.part``.

    Returns:
        ``provider:thread:line``.
    """
    head, _, tail = ref.split("@")[0].rpartition(":")
    return f"{head}:{tail.split('.')[0]}"


def items(ctx: Context, limit: int) -> list[Item]:
    """Choose the first prompts, the labelled sessions first.

    Args:
        ctx: The measure context.
        limit: The count of items.

    Returns:
        At most ``limit`` items.
    """
    found: list[Item] = []
    for provider in PROVIDERS:
        opened = opened_refs(pairs(ctx, provider))
        found += [
            Item(session, frozenset(opened.get(session.root, set[str]())))
            for session in ctx.first_prompts(provider)
        ]
    return labelled_first(
        found,
        lambda item: item.session.ref,
        lambda item: bool(item.related),
        limit,
        ctx.salt,
    )


def bash_commands(stdout: str) -> list[str]:
    """Return the Bash commands of a stream of one session.

    Args:
        stdout: The ``stream-json`` output.

    Returns:
        Each command, in its order.
    """
    found: list[str] = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        entry = cast("dict[str, Any]", event)
        if entry.get("type") != "assistant":
            continue
        message = entry.get("message")
        content = (
            cast("dict[str, Any]", message).get("content")
            if isinstance(message, dict)
            else None
        )
        for block in cast("list[Any]", content or []):
            if not isinstance(block, dict):
                continue
            use = cast("dict[str, Any]", block)
            data = use.get("input")
            if use.get("type") == "tool_use" and isinstance(data, dict):
                command = cast("dict[str, Any]", data).get("command")
                if isinstance(command, str):
                    found.append(command.strip())
    return found


def split(command: str) -> list[str]:
    """Split a shell command into its words.

    Args:
        command: The command.

    Returns:
        The words, or none for a command with bad quotes.
    """
    try:
        return shlex.split(command)
    except ValueError:
        return []


def found_by_code(
    ctx: Context, item: Item, searches: Sequence[Sequence[str]]
) -> tuple[bool, bool]:
    """Run the searches of a session and the rare words of its prompt.

    Args:
        ctx: The measure context.
        item: A labelled item.
        searches: The arguments after ``search`` of each session search.

    Returns:
        If a session search, and if the rare words, find a related ref in
        the first ten hits.
    """
    wanted = {line_of(ref) for ref in item.related}
    limit = ("--limit", str(HITS))
    cwd = item.session.cwd
    replayed = False
    for args in searches:
        words, flags = search_args(args)
        hits = ctx.search(words, cwd, *flags, *limit)
        replayed = replayed or bool(wanted & {line_of(h) for h in hits})
    rare = ctx.search(ctx.rare(item.session.text), cwd, *limit)
    return replayed, bool(wanted & {line_of(h) for h in rare})


def claude_argv(claude: str, binary: Path) -> list[str]:
    """Return the arguments of one headless session.

    Args:
        claude: The ``claude`` command.
        binary: The ``bin/muninn`` of the hooks.

    Returns:
        The command line. It holds no prompt text.
    """
    hooks = {
        event: [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": f"{shlex.quote(str(binary))} {tail}",
                    }
                ]
            }
        ]
        for event, tail in (
            ("SessionStart", "hook session-start --provider claude"),
            ("UserPromptSubmit", "hook prompt --provider claude"),
        )
    }
    return [
        claude,
        "-p",
        "--model",
        MODEL,
        "--effort",
        EFFORT,
        "--output-format",
        "stream-json",
        "--verbose",
        "--no-session-persistence",
        "--setting-sources",
        "",
        "--permission-mode",
        "default",
        "--tools",
        "Bash",
        "--allowedTools",
        ALLOWED,
        "--strict-mcp-config",
        "--settings",
        json.dumps({"hooks": hooks}),
    ]


def session_folder(cwd: str, raw: Path, index: int, tree: Path) -> Path:
    """Return the folder of one session.

    Args:
        cwd: The project folder of the item.
        raw: The temp folder of the tool.
        index: The number of the item.
        tree: The source tree of the tool.

    Returns:
        The project folder, or a new empty folder when the project folder
        is not there or is in the source tree.
    """
    path = Path(cwd)
    inside = {ROOT.resolve(), tree.resolve()}
    if path.is_dir() and not inside & {
        path.resolve(),
        *path.resolve().parents,
    }:
        return path
    folder = raw / f"session-{index}"
    folder.mkdir()
    return folder


def run_items(
    ctx: Context, args: argparse.Namespace, raw: Path, env: dict[str, str]
) -> dict[str, Any]:
    """Run one session for each item and count what it did.

    Args:
        ctx: The measure context.
        args: The parsed options.
        raw: The temp folder of the tool.
        env: The environment of each session.

    Returns:
        The counts of each provider and the count of errors.
    """
    tree = args.source if args.source is not None else ROOT
    argv = claude_argv(args.claude_bin, tree.resolve() / "bin" / "muninn")
    out: dict[str, Any] = {p: dict.fromkeys(FIELDS, 0) for p in PROVIDERS}
    errors = 0
    for index, item in enumerate(items(ctx, args.limit)):
        session = item.session
        prompt = session.text
        if args.mode == "recall_on":
            top = top_hit(ctx, session, ctx.rare(session.text))
            if top is not None:
                prompt += (
                    f"\n\n<muninn-recall>\n{top['ref']}\n"
                    f"{top.get('snippet', '')}\n</muninn-recall>"
                )
        try:
            done = subprocess.run(
                argv,
                input=prompt,
                capture_output=True,
                text=True,
                cwd=session_folder(session.cwd, raw, index, tree),
                env=env,
                timeout=args.timeout,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError):
            errors += 1
            continue
        if done.returncode != 0:
            errors += 1
            continue
        found = bash_commands(done.stdout)
        part = out[session.provider]
        part["cases"] += 1
        part["searched"] += any(
            c.startswith(("muninn search", "muninn know search"))
            for c in found
        )
        part["opened"] += any(c.startswith("muninn open") for c in found)
        if not item.related:
            continue
        part["labelled"] += 1
        wanted = {line_of(ref) for ref in item.related}
        refs = {
            line_of(words[2])
            for words in map(split, found)
            if words[:2] == ["muninn", "open"] and len(words) > 2
        }
        part["model_found"] += bool(wanted & refs)
        searches = [
            words[2:]
            for words in map(split, found)
            if words[:2] == ["muninn", "search"]
        ]
        replayed, rare = found_by_code(ctx, item, searches)
        part["code_found"] += replayed
        part["code_rare_found"] += rare
    return out | {"errors": errors}


def version(claude: str) -> str:
    """Return the version line of the ``claude`` command.

    Args:
        claude: The command.

    Returns:
        Its output without the line end, or an empty text on an error.
    """
    try:
        done = subprocess.run(
            [claude, "--version"],
            capture_output=True,
            text=True,
            timeout=VERSION_TIMEOUT_S,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return ""
    return done.stdout.rstrip("\n")


def main(argv: Sequence[str] | None = None) -> int:
    """Run the live sessions and print one JSON line.

    Args:
        argv: The arguments, or None for ``sys.argv``.

    Returns:
        0 after the run, 2 for a missing input.
    """
    args = parse(argv)
    bad = freeze_problem(args)
    if bad is not None:
        print(f"relevance_live: {bad}", file=sys.stderr)
        return 2
    if not store.db_path(args.home).is_file():
        print(
            "relevance_live: the data folder has no muninn.sqlite",
            file=sys.stderr,
        )
        return 2
    caller = dict(os.environ)
    roots = (
        json.loads(args.roots)
        if args.roots is not None
        else {
            name: str(path)
            for name, path in ingest.default_roots(
                {"HOME": caller.get("HOME", "")}
            ).items()
        }
    )
    tree = args.source if args.source is not None else ROOT
    freeze = None if args.freeze is None else read_freeze(args.freeze)
    with tempfile.TemporaryDirectory() as text:
        raw = Path(text)
        home = raw / "home"
        home.mkdir()
        gone = raw / "gone"
        gone.mkdir()
        copy_store(store.db_path(args.home), store.db_path(home))
        env = caller | {
            "MUNINN_HOME": str(home),
            "PATH": os.pathsep.join(
                [str(tree.resolve() / "bin"), caller.get("PATH", "")]
            ),
        }
        runner = Runner(home, roots, gone)
        try:
            with read_conn(home) as conn:
                ctx = Context(conn, runner, args.split, args.limit, "")
                ctx.roots, ctx.freeze = roots, freeze
                counts = run_items(ctx, args, raw, env)
        finally:
            os.chdir(ROOT)
    meta = {
        "model": MODEL,
        "effort": EFFORT,
        "claude_version": version(args.claude_bin),
        "mode": args.mode,
        "split": args.split,
        "limit": args.limit,
        "timeout": args.timeout,
        "errors": counts.pop("errors"),
    }
    print(json.dumps({"meta": meta, **counts}, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
