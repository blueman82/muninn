"""Run the learner against a fake model program and a real test store."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from functools import partial
from pathlib import Path
from typing import Any
from unittest import mock

from muninn import (
    review_provider_claude,
    review_provider_codex,
    review_settings,
)
from muninn.review_learner import Learner
from tests.cli_support import CliCase
from tests.ingest_support import TID, rollout
from tests.test_classify import codex_meta, reply, user_msg

ROOT = Path(__file__).resolve().parent.parent
REF = re.compile(r"(?:claude|codex):[0-9a-f-]{36}:[0-9]+\.[0-9]+")

PROGRAM = r"""
import json, os, re, shlex, subprocess, sys, time
from pathlib import Path

base = Path(__file__).resolve().parent.parent
plan = json.loads((base / "plan.json").read_text())
sys.path.insert(0, plan["root"])
argv = sys.argv[1:]
prompt = sys.stdin.read()
schema = None
if "--json-schema" in argv:
    schema = json.loads(argv[argv.index("--json-schema") + 1])
if "--output-schema" in argv:
    named = Path(argv[argv.index("--output-schema") + 1])
    schema = json.loads(named.read_text())
GUARDS = ("CLAUDE_CODE_SAFE_MODE", "CLAUDE_CODE_SIMPLE")
with (base / "runs.jsonl").open("a") as log:
    seen = {"argv": argv, "prompt": prompt, "schema": schema}
    seen["cwd"] = os.getcwd()
    seen["files"] = sorted(os.listdir("."))
    seen["unsafe_env"] = [name for name in GUARDS if name in os.environ]
    log.write(json.dumps(seen) + "\n")


def hooks(tool):
    given = json.loads(argv[argv.index("--settings") + 1])
    for entry in given["hooks"]["PreToolUse"]:
        matcher = entry.get("matcher", "")
        if matcher in ("", "*") or re.fullmatch(matcher, tool):
            for hook in entry["hooks"]:
                if hook["type"] == "command":
                    yield hook["command"]


def denies(text):
    try:
        out = json.loads(text)
        inner = out.get("hookSpecificOutput", {})
        return (
            inner.get("permissionDecision") == "deny"
            or out.get("decision") == "block"
        )
    except (ValueError, AttributeError):
        return False


def verdict(tool, text):
    found = "pass"
    for command in hooks(tool):
        done = subprocess.run(
            ["/bin/sh", "-c", command],
            input=text,
            capture_output=True,
            text=True,
        )
        code = done.returncode
        if code == 2 or (code == 0 and denies(done.stdout)):
            return "deny"
        if code != 0:
            found = "error"
    return found


if plan.get("probes"):
    verdicts = [verdict(tool, text) for tool, text in plan["probes"]]
    (base / "verdicts.json").write_text(json.dumps(verdicts))

HOLD = (
    "import sys, time\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from pathlib import Path\n"
    "from muninn import store\n"
    "with store.writer_lock(Path(sys.argv[2]), wait_s=1):\n"
    "    print('ready', flush=True)\n"
    "    time.sleep(3)\n"
)
home = os.environ.get("MUNINN_HOME", "")
if plan.get("hold_lock"):
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLD, plan["root"], plan["home"]],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    (base / "locked.txt").write_text(holder.stdout.readline())
if plan.get("open_ref"):
    found = re.search(r"Bash\(([^() ,]+) open:\*\)", " ".join(argv))
    opened = subprocess.run(
        [found.group(1), "open", plan["open_ref"]],
        capture_output=True,
        text=True,
    )
    (base / "opened.json").write_text(opened.stdout)
if plan.get("search"):
    searched = subprocess.run(plan["search"], capture_output=True, text=True)
    (base / "searched.json").write_text(searched.stdout)
if plan.get("erase"):
    command = [sys.executable, "-m", "muninn", "erase", "--yes"]
    erased = subprocess.run(
        [*command, "--event", plan["erase"]],
        cwd=plan["root"],
        env={**os.environ, "MUNINN_HOME": plan["home"]},
        capture_output=True,
    )
    (base / "erased.txt").write_text(str(erased.returncode))
if plan.get("health"):
    from muninn import obs_status, store

    conn = store.connect_ro(store.db_path(Path(home)))
    rows = obs_status.review_health(conn, time.time(), Path(home))
    conn.close()
    (base / "health.json").write_text(json.dumps(rows))
time.sleep(plan.get("sleep", 0))
if plan.get("status"):
    from muninn.query.index_age import freshness

    status = json.loads((Path(home) / "status.json").read_text())
    (base / "fresh.json").write_text(json.dumps(freshness(status)))
mode = plan.get("mode", "ok")
if mode == "hang":
    child = subprocess.Popen(
        ["/bin/sleep", "60"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    (base / "pids.tmp").write_text(json.dumps([os.getpid(), child.pid]))
    (base / "pids.tmp").replace(base / "pids.json")
    time.sleep(60)
if mode == "fail":
    sys.exit(1)
answer = plan.get("answer", {"items": plan["items"]})
if argv[:1] == ["exec"]:
    read = shlex.join([plan["root"] + "/bin/muninn", "search", "zebra"])
    script = plan.get("command", read)
    tool = {
        "type": "command_execution",
        "command": shlex.join(["/bin/zsh", "-lc", script]),
        "aggregated_output": "x" * 300000,
    }
    said = {"type": "agent_message", "text": json.dumps(answer)}
    extra = [{"type": plan["extra"]}] if plan.get("extra") else []
    for item in (tool, *extra, said):
        print(json.dumps({"type": "item.completed", "item": item}))
else:
    envelope = {"type": "result", "subtype": "success", "is_error": False}
    if mode == "is_error":
        envelope = {"type": "result", "subtype": "error", "is_error": True}
    else:
        envelope["structured_output"] = answer
    print(json.dumps(envelope))
"""


def ref(line: int, tid: str = TID) -> str:
    """Return the REF of the first part of a Codex rollout line."""
    return f"codex:{tid}:{line}.1"


def item(
    sentence: str,
    line: int,
    quote: str,
    context: int | None = None,
    tid: str = TID,
) -> dict[str, Any]:
    """Build one knowledge item as the model program answers it."""
    return {
        "sentence": sentence,
        "kind": "decision",
        "ref": ref(line, tid),
        "quote": quote,
        "context_ref": None if context is None else ref(context, tid),
    }


class LearnerRunCase(CliCase):
    """Drive the learner with fake claude and codex programs on PATH."""

    def setUp(self) -> None:
        super().setUp()
        programs = self.tmp / "fakebin"
        programs.mkdir()
        for name in ("claude", "codex"):
            path = programs / name
            path.write_text(f"#!{sys.executable}\n{PROGRAM}")
            path.chmod(0o755)
        self.env |= {
            "PATH": f"{programs}:/usr/bin:/bin",
            "MUNINN_PYTHON": sys.executable,
        }
        self.enterContext(mock.patch.dict(os.environ, self.env, clear=True))
        self.present = True
        for module, name in (
            (review_provider_claude, "claude"),
            (review_provider_codex, "codex"),
        ):
            find = partial(self.find, programs / name)
            self.enterContext(
                mock.patch.object(module, "find_executable", find)
            )
        self.plan: dict[str, Any] = {
            "root": str(ROOT),
            "home": str(self.home),
            "items": [],
        }
        self.set_plan()

    def find(self, path: Path) -> str | None:
        """Stand in for the executable lookup. Never find a real program."""
        return str(path) if self.present else None

    def set_plan(self, **changes: Any) -> None:
        """Change what the fake program does on its next run."""
        self.plan |= changes
        (self.tmp / "plan.json").write_text(json.dumps(self.plan))

    def learn_on(self) -> None:
        """Turn learning on through the command line."""
        code, out, _ = self.muninn("learn", "on")
        self.assertEqual(code, 0, out)

    def provider(self, name: str) -> None:
        """Select the provider in the settings file."""
        settings = review_settings.load(self.home)
        review_settings.save(
            self.home, settings.model_copy(update={"provider": name})
        )

    def meta(self, tid: str = TID) -> dict[str, Any]:
        """Return the first record of a rollout in the test repository."""
        return codex_meta("user", tid, cwd=str(self.repo))

    def request(self, tid: str = TID) -> None:
        """Index the sources and queue one session by request."""
        self.run_ingest()
        code, out, _ = self.muninn("learn", "request", "--session", tid)
        self.assertEqual(code, 0, out)

    def queue(self, *texts: str) -> Path:
        """Turn learning on and queue a session of alternating turns."""
        self.learn_on()
        path = self.session(TID, *texts)
        self.request()
        return path

    def queue_records(self, records: list[dict[str, Any]]) -> None:
        """Turn learning on and queue a session of explicit records."""
        self.learn_on()
        self.write(rollout(), [self.meta(), *records])
        self.request()

    def second_part(self, **changes: Any) -> None:
        """Save one item, then queue a second part with another message."""
        first = "Use zebra storage."
        self.set_plan(items=[item(first, 2, "use zebra storage")])
        path = self.queue("use zebra storage", "ok")
        self.drain()
        self.assertEqual(self.sentences(), [first])
        self.append(path, [user_msg(3, "use tabs"), reply(4, "ok")])
        self.run_ingest()
        self.set_plan(items=[item("Use tabs.", 4, "use tabs")], **changes)

    def learn_once(self, offset: float = 0.0) -> None:
        """Run one tick of a new learner."""
        Learner(self.home).tick(time.time() + offset)

    def drain(self, ticks: int = 4) -> None:
        """Run several ticks so that all waiting parts get a run."""
        for _ in range(ticks):
            self.learn_once()

    def runs(self) -> list[dict[str, Any]]:
        """Return the argv and prompt of each program run."""
        path = self.tmp / "runs.jsonl"
        if not path.exists():
            return []
        return [json.loads(x) for x in path.read_text().splitlines()]

    def refs(self, run: dict[str, Any]) -> set[str]:
        """Return the event refs that a prompt names."""
        return set(REF.findall(run["prompt"]))

    def value(self, sql: str) -> Any:
        """Return the first column of the first row."""
        return self.conn.execute(sql).fetchone()[0]

    def known(self) -> list[dict[str, Any]]:
        """Return the knowledge that the owner list shows."""
        code, out, _ = self.muninn("know", "list")
        self.assertEqual(code, 0, out)
        return out["knowledge"]

    def sentences(self) -> list[str]:
        """Return the stored note texts, sorted."""
        return sorted(view["body"]["content"] for view in self.known())

    def stored(self) -> list[str]:
        """Return the note texts in the store, also those an erase hides."""
        rows = self.conn.execute(
            "SELECT json_extract(content_json,'$.content') "
            "FROM knowledge_version ORDER BY 1"
        )
        return [row[0] for row in rows]
