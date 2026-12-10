"""The live tool runs headless Claude sessions with a fixed model."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from functools import cache
from pathlib import Path
from typing import Any

from tests.test_relevance_measure import (
    CANARY,
    FIXTURE,
    ROOT,
    base_env,
    digests,
    make_home,
)

VERSION = "9.9.9 (Claude Code)"
PROVIDERS = ("claude", "codex")
MODES = ("advisory", "recall_on")
LIMIT = 20
FIELDS = {
    "cases",
    "searched",
    "opened",
    "labelled",
    "model_found",
    "code_found",
    "code_rare_found",
}
META = {
    "model",
    "effort",
    "claude_version",
    "mode",
    "split",
    "limit",
    "timeout",
    "errors",
}
DEFAULT_TIMEOUT = 300
ALLOWED = (
    "Bash(muninn search:*),Bash(muninn open:*),"
    "Bash(muninn know search:*),Bash(muninn know context:*)"
)
LIMITS = (
    ("--setting-sources", ""),
    ("--permission-mode", "default"),
    ("--tools", "Bash"),
    ("--allowedTools", ALLOWED),
)
REF = re.compile(r"muninn open ((?:claude|codex):[\w-]+:\d+(?:\.\d+)?)")
FORBIDDEN = ("--dangerously-skip-permissions", "--add-dir")
HOOKS = {
    "SessionStart": "hook session-start --provider claude",
    "UserPromptSubmit": "hook prompt --provider claude",
}
OPEN_TAG = "\n\n<muninn-recall>"
CLOSE_TAG = "</muninn-recall>"
FAKE = """#!@PYTHON@
import json
import os
import sys
import time

args = sys.argv[1:]
if args == ["--version"]:
    print(@VERSION@)
    sys.exit(0)
prompt = sys.stdin.read()
if os.environ.get("FAKE_CLAUDE_SLEEP"):
    time.sleep(float(os.environ["FAKE_CLAUDE_SLEEP"]))
settings = None
if "--settings" in args:
    value = args[args.index("--settings") + 1]
    if value.lstrip().startswith("{"):
        settings = json.loads(value)
    else:
        with open(value) as handle:
            settings = json.load(handle)
home = os.environ.get("MUNINN_HOME", "")
record = {
    "argv": args,
    "stdin": prompt,
    "home": home,
    "store": os.path.isfile(os.path.join(home, "muninn.sqlite")),
    "path": os.environ.get("PATH", ""),
    "cwd": os.getcwd(),
    "listing": sorted(os.listdir(".")),
    "settings": settings,
}
with open(os.environ["FAKE_CLAUDE_LOG"], "a") as log:
    log.write(json.dumps(record) + "\\n")
for line in @STREAM@:
    print(line)
"""


def fixture_refs() -> list[str]:
    """Return each ref that a fixture thread opens.

    Returns:
        The refs of the ``muninn open`` calls of the fixture.
    """
    found: set[str] = set()
    for path in FIXTURE.rglob("*.jsonl"):
        found.update(REF.findall(path.read_text()))
    return sorted(found)


def bash(ident: str, command: str) -> dict[str, Any]:
    """Return one stream line with a Bash tool call.

    Args:
        ident: The ID of the tool call.
        command: The command of the call.

    Returns:
        The stream line.
    """
    use = {
        "type": "tool_use",
        "id": ident,
        "name": "Bash",
        "input": {"command": command},
    }
    return {"type": "assistant", "message": {"content": [use]}}


def stream() -> list[dict[str, Any]]:
    """Return the stream of each fake session.

    The session searches, then opens each ref of the fixture.

    Returns:
        The stream lines.
    """
    lines = [bash("toolu_0", 'muninn search "cache evict"')]
    for index, ref in enumerate(fixture_refs(), start=1):
        command = f"muninn open {ref} --context 3"
        lines.append(bash(f"toolu_{index}", command))
    done = {"type": "result", "subtype": "success", "result": "done"}
    return [*lines, done]


def write_fake(folder: Path) -> Path:
    """Write a fake ``claude`` command that logs each call.

    Args:
        folder: The folder for the command.

    Returns:
        The path of the command.
    """
    path = folder / "claude"
    text = (
        FAKE.replace("@PYTHON@", sys.executable)
        .replace("@VERSION@", repr(VERSION))
        .replace("@STREAM@", repr([json.dumps(i) for i in stream()]))
    )
    path.write_text(text)
    path.chmod(0o755)
    return path


def real(path: str | Path) -> str:
    """Return the full real path of a path.

    Args:
        path: The path.

    Returns:
        The path that the computer gives back.
    """
    return os.path.realpath(path)


@cache
def live_runs() -> dict[str, Any]:
    """Run the live tool in both modes with the fake command.

    Returns:
        The processes, the logged calls and the facts of the setting.
    """
    with tempfile.TemporaryDirectory() as text:
        raw = Path(text)
        home, roots = make_home(raw)
        fake = write_fake(raw)
        log = raw / "calls.jsonl"
        env = base_env(raw) | {"FAKE_CLAUDE_LOG": str(log)}
        before = digests(raw / "store") | digests(raw / "roots")
        runs: dict[str, Any] = {}
        counts: dict[str, int] = {}
        for mode in MODES:
            runs[mode] = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "tools.relevance_live",
                    "--home",
                    str(home),
                    "--roots",
                    roots,
                    "--split",
                    "all",
                    "--limit",
                    str(LIMIT),
                    "--claude-bin",
                    str(fake),
                    "--mode",
                    mode,
                ],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                timeout=600,
                check=False,
            )
            lines = log.read_text().splitlines() if log.exists() else []
            counts[mode] = len(lines) - sum(counts.values())
        calls: list[dict[str, Any]] = []
        if log.exists():
            lines = log.read_text().splitlines()
            calls = [json.loads(line) for line in lines]
        advisory = calls[: counts["advisory"]]
        return runs | {
            "calls": calls,
            "advisory_calls": advisory,
            "recall_calls": calls[counts["advisory"] :],
            "store_home": real(home),
            "caller_home": real(raw / "data"),
            "before": before,
            "after": digests(raw / "store") | digests(raw / "roots"),
        }


def parsed(mode: str) -> dict[str, Any]:
    """Return the JSON object of one run of the live tool.

    Args:
        mode: The mode of the run.

    Returns:
        The object that the run printed.
    """
    done: subprocess.CompletedProcess[str] = live_runs()[mode]
    return json.loads(done.stdout)


def calls() -> list[dict[str, Any]]:
    """Return the logged calls of both runs.

    Returns:
        One record for each call of the fake command.
    """
    found: list[dict[str, Any]] = live_runs()["calls"]
    return found


class LiveToolTests(unittest.TestCase):
    """The output of the live tool with a fake ``claude`` command."""

    def test_each_mode_exits_zero_with_one_json_line(self) -> None:
        for mode in MODES:
            done: subprocess.CompletedProcess[str] = live_runs()[mode]
            with self.subTest(mode=mode):
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(done.stdout.strip().count("\n"), 0)

    def test_meta_records_model_effort_and_version(self) -> None:
        for mode in MODES:
            meta = parsed(mode)["meta"]
            with self.subTest(mode=mode):
                self.assertEqual(set(meta), META)
                self.assertEqual(meta["model"], "opus")
                self.assertEqual(meta["effort"], "medium")
                self.assertEqual(meta["claude_version"], VERSION)
                self.assertEqual(meta["mode"], mode)
                self.assertEqual(meta["split"], "all")
                self.assertEqual(meta["limit"], LIMIT)
                self.assertEqual(meta["timeout"], DEFAULT_TIMEOUT)
                self.assertEqual(meta["errors"], 0)

    def test_each_provider_has_its_counts(self) -> None:
        out = parsed("advisory")
        self.assertEqual(set(out), {"meta", *PROVIDERS})
        total = 0
        for provider in PROVIDERS:
            part = out[provider]
            with self.subTest(provider=provider):
                self.assertEqual(set(part), FIELDS)
                self.assertEqual(part["searched"], part["cases"])
                self.assertEqual(part["opened"], part["cases"])
                self.assertGreaterEqual(part["labelled"], 1)
                self.assertEqual(part["model_found"], part["labelled"])
                self.assertLessEqual(part["labelled"], part["cases"])
                self.assertLessEqual(part["code_found"], part["labelled"])
                self.assertLessEqual(part["code_rare_found"], part["labelled"])
            total += part["cases"]
        self.assertGreaterEqual(total, 1)
        self.assertLessEqual(total, LIMIT)

    def test_fixture_has_an_opened_ref(self) -> None:
        self.assertGreaterEqual(len(fixture_refs()), 2)

    def test_output_holds_no_transcript_text(self) -> None:
        for mode in MODES:
            done: subprocess.CompletedProcess[str] = live_runs()[mode]
            with self.subTest(mode=mode):
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertNotEqual(done.stdout.strip(), "")
                self.assertNotIn(CANARY, done.stdout + done.stderr)
                self.assertNotIn("cache evict", done.stdout)

    def test_store_and_transcripts_stay_the_same(self) -> None:
        runs = live_runs()
        self.assertGreater(len(runs["before"]), 0)
        self.assertEqual(runs["before"], runs["after"])


if __name__ == "__main__":
    unittest.main()
