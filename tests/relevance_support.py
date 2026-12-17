"""A synthetic store with template runs, later targets and other folders."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from tests.test_relevance_measure import CANARY, ROOT, base_env

ALPHA = "/nonexistent-muninn-scn/alpha"
LONELY = "/nonexistent-muninn-scn/lonely"
FACTORY = "/nonexistent-muninn-scn/.codeumbrella/runs/r1/work"
TEMPLATE = (
    "Nightly ocelot sweep: inspect every broken pipeline stage, "
    "collect flaky shards and summarize outcomes."
)
ROUTINE = "Weekly gibbon digest please."
LOST_ITEM = "K_" + "7" * 32
LOST_BLOCKS = 53


def sid(number: int) -> str:
    """Return a synthetic session ID with its own call-log tag.

    Args:
        number: The number of the session.

    Returns:
        The session ID.
    """
    return f"5ce{number:05x}-0000-4000-8000-000000000000"


T = [sid(n) for n in range(1, 6)]
F = [sid(n) for n in range(11, 15)]
WALRUS, HERON, Q1, Q2, Q3, Q4, L1, G1, DESK = (sid(n) for n in range(21, 30))


def _opens(*targets: str) -> list[str]:
    """Return a search and an open command for each target.

    Args:
        *targets: The session IDs to open.

    Returns:
        The commands in their order.
    """
    refs = [f"muninn open claude:{t}:2.1" for t in targets]
    return ['muninn search "zq words"', *refs]


# Session, day and hour, folder, entrypoint, first prompt, commands.
SESSIONS: list[tuple[str, str, str, str, str, list[str]]] = [
    *[
        (
            ident,
            f"2026-11-0{n}T00",
            ALPHA,
            "sdk-cli",
            f"{TEMPLATE} Run tapir{n}.",
            [],
        )
        for n, ident in enumerate(T, start=1)
    ],
    *[
        (ident, f"2026-11-0{n}T05", ALPHA, "cli", ROUTINE, [])
        for n, ident in enumerate(F, start=2)
    ],
    (WALRUS, "2026-11-06T10", ALPHA, "cli", "walrus lexicon rename", []),
    (HERON, "2026-11-06T11", ALPHA, "cli", "heron ledger migration", []),
    (G1, "2026-11-07T10", FACTORY, "cli", "badger factory chore", []),
    (DESK, "2026-11-07T11", ALPHA, "claude-desktop", "lemur desk note", []),
    (
        Q1,
        "2026-11-08T10",
        ALPHA,
        "cli",
        "walrus lexicon imports",
        _opens(WALRUS),
    ),
    (Q2, "2026-11-09T10", ALPHA, "cli", "ibis quorum vote", _opens(L1)),
    (
        Q3,
        "2026-11-09T11",
        ALPHA,
        "cli",
        "heron ledger rows",
        _opens(HERON, L1),
    ),
    (
        Q4,
        "2026-11-10T10",
        LONELY,
        "cli",
        "marmot exporter port",
        _opens(WALRUS),
    ),
    (L1, "2026-11-12T10", ALPHA, "cli", "ibis quorum ballot", []),
]


def _lines(
    session: str,
    stamp: str,
    cwd: str,
    entry: str,
    prompt: str,
    commands: list[str],
) -> list[dict[str, Any]]:
    """Return the transcript lines of one synthetic session.

    Args:
        session: The session ID.
        stamp: The day and the hour of the start.
        cwd: The project folder.
        entry: The entrypoint.
        prompt: The first prompt.
        commands: The Bash commands of the session.

    Returns:
        A prompt, a reply and then one call and result for each command.
    """
    parts: list[tuple[str, Any]] = [
        ("user", prompt),
        ("assistant", [{"type": "text", "text": f"{CANARY} done"}]),
    ]
    for index, command in enumerate(commands):
        use = {
            "type": "tool_use",
            "id": f"toolu_{index}",
            "name": "Bash",
            "input": {"command": command},
        }
        result = {
            "type": "tool_result",
            "tool_use_id": f"toolu_{index}",
            "content": "ok",
        }
        parts += [("assistant", [use]), ("user", [result])]
    out: list[dict[str, Any]] = []
    for number, (role, content) in enumerate(parts, start=1):
        message: dict[str, Any] = {"role": role, "content": content}
        if role == "assistant":
            message |= {
                "id": f"msg-{session}-{number}",
                "type": "message",
                "model": "synthetic",
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {},
            }
        line: dict[str, Any] = {
            "parentUuid": None,
            "isSidechain": False,
            "userType": "external",
            "cwd": cwd,
            "sessionId": session,
            "version": "0.0.0",
            "gitBranch": "main",
            "entrypoint": entry,
            "timestamp": f"{stamp}:{number:02d}:00.000Z",
            "type": role,
            "uuid": f"{session}-{number}",
            "message": message,
        }
        if number == 1:
            line["origin"] = {"kind": "human"}
        out.append(line)
    return out


def _start_block(actor: str, at: float) -> str:
    """Return one start-block line of a call log.

    Args:
        actor: The actor of the line.
        at: The time of the line.

    Returns:
        The JSON line.
    """
    return json.dumps(
        {
            "actor": actor,
            "at": at,
            "cmd": "hook session-start",
            "knowledge_ids": [LOST_ITEM],
        }
    )


def _ingested(
    raw: Path, name: str, transcripts: dict[str, list[dict[str, Any]]]
) -> tuple[Path, str]:
    """Write synthetic Claude transcripts and ingest them.

    Args:
        raw: The folder of the synthetic setting.
        name: The name of the transcript folder.
        transcripts: The lines of each session ID.

    Returns:
        The data folder and the JSON map of the transcript roots.
    """
    base = raw / name
    roots = {
        root: str(base / root)
        for root in ("claude-projects", "codex-sessions")
    }
    project = base / "claude-projects" / f"-{name}"
    project.mkdir(parents=True)
    (base / "codex-sessions").mkdir()
    for ident, lines in transcripts.items():
        text = "".join(json.dumps(line) + "\n" for line in lines)
        (project / f"{ident}.jsonl").write_text(text)
    home = raw / f"{name}-store"
    home.mkdir()
    env = base_env(raw) | {
        "MUNINN_HOME": str(home),
        "MUNINN_ROOTS": json.dumps(roots),
    }
    subprocess.run(
        [sys.executable, "-m", "muninn", "ingest"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
        check=True,
    )
    return home, json.dumps(roots)


def make_sibling_store(raw: Path) -> tuple[Path, str]:
    """Write a template group whose one hit has a different text.

    The first run replies in the folder of the last run, and that reply
    starts with other words. No other two events of the runs share a folder.

    Args:
        raw: The folder of the synthetic setting.

    Returns:
        The data folder and the JSON map of the transcript roots.
    """
    folders = [f"/nonexistent-muninn-scn/echo{n}" for n in range(1, 6)]
    transcripts = {
        sid(30 + n): _lines(
            sid(30 + n),
            f"2026-11-0{n}T00",
            folder,
            "sdk-cli",
            TEMPLATE,
            [],
        )
        for n, folder in enumerate(folders, start=1)
    }
    reply = transcripts[sid(31)][1]
    reply["cwd"] = folders[-1]
    reply["message"]["content"] = [
        {"type": "text", "text": f"Result: {TEMPLATE}"}
    ]
    return _ingested(raw, "echo", transcripts)


def make_scenario(raw: Path, late_opener: bool = False) -> tuple[Path, str]:
    """Write the synthetic transcripts, ingest them and add a call log.

    The call log gets start blocks of lost sessions. Two newer blocks are
    of a template session and of a different session.

    Args:
        raw: The folder of the synthetic setting.
        late_opener: The last template run opens a later session.

    Returns:
        The data folder and the JSON map of the transcript roots.
    """
    transcripts = {session[0]: _lines(*session) for session in SESSIONS}
    if late_opener:
        ident, stamp, cwd, entry, prompt, _ = SESSIONS[4]
        transcripts[ident] = _lines(
            ident, stamp, cwd, entry, prompt, _opens(L1)
        )
    home, roots = _ingested(raw, "scn", transcripts)
    blocks = [
        _start_block(f"claude:zz{n:08d}", 1794800000.0 + n)
        for n in range(LOST_BLOCKS)
    ]
    blocks += [
        _start_block(f"claude:{ident[:12]}", 1794900000.0)
        for ident in (T[1], WALRUS)
    ]
    with (home / "calls.jsonl").open("a", encoding="utf-8") as log:
        log.write("\n".join(blocks) + "\n")
    return home, roots
