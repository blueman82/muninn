"""The stage log of the prompt hook: no miss key and no text."""

from __future__ import annotations

import io
import json
import os
import sys
from typing import Any
from unittest import mock

from muninn import cli, hook, obs
from tests import test_classify as tc
from tests.hook_support import RecallCase

MISSES = {"miss_zero", "miss_outside", "miss_floor"}
CANARY = "CANARY-HOOK-" + "q7" * 9


class HookOutcomeTests(RecallCase):
    """The prompt hook reads no store, so it logs no stage count."""

    provider = "claude"

    def traced(
        self,
        prompt: str = "alphaterm betaterm gammaterm",
        env: dict[str, str] | None = None,
        **kw: object,
    ) -> tuple[dict[str, Any], dict[str, object]]:
        """Run the hook and return its trace and answer.

        Args:
            prompt: The prompt to submit.
            env: Environment entries that override the test environment.
            **kw: Payload fields that override the defaults.

        Returns:
            The trace dict and the provider JSON.
        """
        trace: dict[str, Any] = {}
        payload = {
            "hook_event_name": "UserPromptSubmit",
            "cwd": self.scope.project_id,
            "session_id": "sess-now",
            "prompt": prompt,
        } | kw
        out = hook.prompt_submit(
            payload, self.provider, self.env | (env or {}), trace=trace
        )
        return trace, out

    def calls(self, payload: dict[str, object]) -> list[dict[str, Any]]:
        """Run ``muninn hook prompt`` through ``cli.main`` with a payload.

        Args:
            payload: Payload piped to stdin.

        Returns:
            The ``calls.jsonl`` lines, parsed; empty when none was written.
        """
        stdin = mock.Mock(buffer=io.BytesIO(json.dumps(payload).encode()))
        with (
            mock.patch.dict(os.environ, self.env),
            mock.patch.object(sys, "stdin", stdin),
            mock.patch.object(sys, "stdout", io.StringIO()),
        ):
            cli.main(["hook", "prompt", "--provider", self.provider])
        log = self.home / "calls.jsonl"
        return (
            [json.loads(x) for x in log.read_text().splitlines()]
            if (log.exists())
            else []
        )

    def test_advisory_prompt_has_no_stages(self) -> None:
        self.talk("a", "alphaterm betaterm gammaterm deltaterm here")
        self.noise(self.repo)
        trace, out = self.traced()
        self.assertIn("hookSpecificOutput", out)
        self.assertEqual(trace, {"skipped": "recall_advisory"})

    def test_skip_paths_log_no_miss(self) -> None:
        self.noise(self.repo)
        sub = self.tmp / "sub.jsonl"
        first = (
            tc.subagent_meta("thr-s")
            if self.provider == "codex"
            else {"isSidechain": True, "sessionId": "sess-sub"}
        )
        sub.write_text(json.dumps(first) + "\n")
        (self.home / "recall.off").write_text("")
        trace, _ = self.traced()
        self.assertEqual(trace["skipped"], "recall_off")
        (self.home / "recall.off").unlink()
        trace, out = self.traced(transcript_path=str(sub))
        self.assertEqual(out, {})
        for found in (trace, self.traced(env={"MUNINN_HOOK_DISABLE": "1"})[0]):
            self.assertNotIn("stages", found)

    def test_disabled_hook_writes_no_line_and_skip_logs_no_miss(self) -> None:
        self.noise(self.repo)
        payload: dict[str, object] = {
            "hook_event_name": "UserPromptSubmit",
            "cwd": self.scope.project_id,
            "prompt": "alphaterm betaterm gammaterm",
        }
        self.env["MUNINN_HOOK_DISABLE"] = "1"
        for mode in (None, "recall.off", "recall.advisory"):
            with self.subTest(mode=mode):
                if mode is not None:
                    (self.home / mode).write_text("")
                self.assertEqual(self.calls(payload), [])
                if mode is not None:
                    (self.home / mode).unlink()
        del self.env["MUNINN_HOOK_DISABLE"]
        (self.home / "recall.off").write_text("")
        (call,) = self.calls(payload)  # a skipped call still logs once
        self.assertFalse(MISSES & set(call.get("stages", {})))

    def test_end_to_end_line_has_no_stages_and_no_text(self) -> None:
        self.noise(self.repo)
        call = self.calls(
            {
                "hook_event_name": "UserPromptSubmit",
                "cwd": self.scope.project_id,
                "session_id": "sess-now",
                "prompt": f"{CANARY} betaterm gammaterm",
            }
        )[-1]
        self.assertEqual(call["cmd"], "hook prompt")
        self.assertNotIn("stages", call)
        raw = (self.home / "calls.jsonl").read_text()
        self.assertNotIn(CANARY, raw)
        self.assertNotIn("query_sha12", raw)

    def test_stage_line_with_new_keys_stays_under_1kib(self) -> None:
        stages = {
            "matches": 10**9,
            "in_scope": 10**9,
            "floor_dropped": 10**9,
            "returned": 3,
            "pool_error": 1,
            "miss_zero": 1,
            "miss_outside": 1,
            "miss_floor": 1,
        }
        log = self.home / "calls.jsonl"
        for key in ("returned_ids", "knowledge_ids"):
            log.unlink(missing_ok=True)
            obs.log_call(
                self.home,
                {
                    "cmd": "search",
                    "stages": stages,
                    key: (["K_" + "a" * 32] if key == "knowledge_ids" else [1])
                    * 999,
                },
            )
            raw = log.read_bytes()
            self.assertLessEqual(len(raw), 1024)
            self.assertTrue(raw.endswith(b"\n"))
            self.assertEqual(len(raw.splitlines()), 1)
            self.assertEqual(json.loads(raw)["stages"], stages)
        log.unlink()
        obs.log_call(
            self.home,
            {
                "cmd": "search",
                "stages": stages,
                "knowledge_ids": [f"K_{n:032x}" for n in range(500)],
                "returned_ids": list(range(500)),
            },
        )
        raw = log.read_bytes()
        self.assertLessEqual(len(raw), 1024)
        self.assertEqual(len(raw.splitlines()), 1)
        self.assertEqual(json.loads(raw)["stages"], stages)


class CodexOutcomeTests(HookOutcomeTests):
    """The same outcomes for the Codex provider."""

    provider = "codex"
