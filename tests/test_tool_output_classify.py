"""Classify keeps full tool output, reasoning and harness records.

Every record here is synthetic. Key names mirror real Codex rollouts and
Claude transcripts. No test uses transcript text.
"""

from __future__ import annotations

import json
import unittest

from muninn import classify as c
from muninn.hook_retrieval import RETRIEVAL_HINT
from tests.classify_claude_support import (
    SESSION,
    bash,
    claude_rec,
    queued_attachment,
    run_claude,
    text_block,
    tool_result,
)
from tests.classify_support import (
    EXEC_ARGS,
    TS,
    codex_meta,
    fc_output,
    function_call,
    item,
    reply,
    run_codex,
    subagent_meta,
    user_msg,
)

WORD = "zephyrquill"
IMAGE_DATA = "QUJDREVGR0hJSktMTU5PUA=="
RUNNING = (
    "Chunk ID: a1\nWall time: 1.0 seconds\n"
    "Process running with session ID 7\nOutput:\nfirst part\n"
)


def big_text() -> str:
    """Return an output of about 300 KiB with WORD on its last line.

    Returns:
        The output text.
    """
    row = "0123456789abcdef" * 4 + "\n"
    return row * (300 * 1024 // len(row)) + f"last line {WORD}\n"


def outputs(events: list[c.EventRec]) -> list[c.EventRec]:
    """Return only the ``tool_output`` events.

    Args:
        events: Classified events.

    Returns:
        The events of kind ``tool_output``.
    """
    return [event for event in events if event.kind == "tool_output"]


def exec_run(arguments: str, output: object) -> list[c.EventRec]:
    """Classify one Codex exec call and its output.

    Args:
        arguments: The JSON arguments of the call.
        output: The output payload.

    Returns:
        Every event of the rollout.
    """
    records = [
        codex_meta(),
        function_call(1, "exec_command", arguments, "c1"),
        fc_output(2, "c1", output),
    ]
    events, _ = run_codex(records)
    return events


def attachment(value: dict[str, object]) -> dict[str, object]:
    """Build a Claude attachment record.

    Args:
        value: The attachment object.

    Returns:
        The record.
    """
    return {
        "type": "attachment",
        "attachment": value,
        "isSidechain": False,
        "uuid": "u1",
        "timestamp": TS,
        "sessionId": SESSION,
    }


class CodexToolOutputTests(unittest.TestCase):
    """Muninn keeps Codex tool output in full."""

    def test_full_output_is_one_tool_output_event(self) -> None:
        big = big_text()
        found = outputs(exec_run(EXEC_ARGS, big))
        self.assertEqual(len(found), 1)
        event = found[0]
        self.assertEqual(event.text, big)
        self.assertEqual(event.tag, "exec_command")
        self.assertEqual(event.call_id, "c1")
        self.assertEqual(event.flags & 4, 0)

    def test_short_output_without_an_error_is_kept(self) -> None:
        found = outputs(exec_run(EXEC_ARGS, f"all fine {WORD}\n"))
        self.assertEqual([e.text for e in found], [f"all fine {WORD}\n"])

    def test_output_of_a_muninn_call_is_not_kept(self) -> None:
        args = json.dumps({"cmd": "muninn search zebra"})
        self.assertEqual(outputs(exec_run(args, f"{WORD}\n")), [])
        control = outputs(exec_run(EXEC_ARGS, f"control {WORD}\n"))
        self.assertEqual(len(control), 1)

    def test_output_with_a_muninn_marker_is_not_kept(self) -> None:
        for text in (
            f"<muninn-memory a>\n{WORD}\n",
            f"<muninn-retrieval>\n{WORD}\n</muninn-retrieval>",
        ):
            with self.subTest(text=text[:20]):
                self.assertEqual(outputs(exec_run(EXEC_ARGS, text)), [])
        control = outputs(exec_run(EXEC_ARGS, f"control {WORD}\n"))
        self.assertEqual(len(control), 1)

    def test_transcript_read_and_nested_transcript_are_kept(self) -> None:
        args = json.dumps({"cmd": "cat /u/.claude/projects/p/s.jsonl"})
        nested = '{"type":"session_meta","payload":{}}\n' + WORD
        found = outputs(exec_run(args, nested))
        self.assertEqual([e.text for e in found], [nested])

    def test_output_of_an_unknown_call_is_kept(self) -> None:
        events, _ = run_codex([codex_meta(), fc_output(1, "nope", WORD)])
        found = outputs(events)
        self.assertEqual([e.text for e in found], [WORD])
        self.assertIsNone(found[0].tag)

    def test_write_stdin_output_belongs_to_its_exec_call(self) -> None:
        stdin = json.dumps({"session_id": 7, "chars": ""})
        records = [
            codex_meta(),
            function_call(1, "exec_command", EXEC_ARGS, "c1"),
            fc_output(2, "c1", RUNNING),
            function_call(3, "write_stdin", stdin, "c2"),
            fc_output(4, "c2", f"Output:\n{WORD}\n"),
        ]
        events, _ = run_codex(records)
        later = [e for e in outputs(events) if WORD in e.text]
        self.assertEqual(len(later), 1)
        self.assertEqual(later[0].call_id, "c1")
        self.assertEqual(later[0].tag, "write_stdin")

    def test_image_output_keeps_text_and_leaves_out_the_data(self) -> None:
        blocks = [
            {"type": "input_text", "text": f"caption {WORD}"},
            {
                "type": "input_image",
                "image_url": f"data:image/png;base64,{IMAGE_DATA}",
            },
        ]
        found = outputs(exec_run(EXEC_ARGS, blocks))
        self.assertEqual(len(found), 1)
        self.assertIn(f"caption {WORD}", found[0].text)
        self.assertIn("[image]", found[0].text)
        self.assertNotIn(IMAGE_DATA, found[0].text)


class CodexRecordTests(unittest.TestCase):
    """Muninn keeps Codex reasoning, developer text and replay history."""

    def test_reasoning_summary_is_a_reasoning_event(self) -> None:
        payload = {
            "type": "reasoning",
            "id": "r1",
            "summary": [{"type": "summary_text", "text": f"plan {WORD}"}],
            "encrypted_content": "gAAAAENCRYPTEDDATA",
        }
        events, _ = run_codex([codex_meta(), item(payload, 1)])
        found = [e for e in events if e.kind == "reasoning"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].role, "assistant")
        self.assertIn(f"plan {WORD}", found[0].text)
        self.assertNotIn("gAAAAENCRYPTEDDATA", found[0].text)

    def test_developer_message_is_a_harness_event(self) -> None:
        record = user_msg(1, f"rules {WORD}", role="developer")
        events, _ = run_codex([codex_meta(), record])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, "harness")
        self.assertEqual(events[0].tag, "developer")
        self.assertIn(f"rules {WORD}", events[0].text)

    def test_inherited_history_is_kept_with_the_replay_flag(self) -> None:
        records = [
            subagent_meta(k=5),
            user_msg(2, f"inherited {WORD}"),
            user_msg(6, "own words of the agent"),
        ]
        events, _ = run_codex(records)
        old = [e for e in events if WORD in e.text]
        own = [e for e in events if "own words" in e.text]
        self.assertEqual(len(old), 1)
        self.assertEqual(old[0].flags & 8, 8)
        self.assertEqual(len(own), 1)
        self.assertEqual(own[0].flags & 8, 0)

    def test_reply_and_tool_call_have_no_size_cap(self) -> None:
        long_reply = "r" * (100 * 1024)
        long_args = json.dumps({"cmd": "echo " + "a" * (10 * 1024)})
        records = [
            codex_meta(),
            reply(1, long_reply),
            function_call(2, "exec_command", long_args, "c9"),
        ]
        events, _ = run_codex(records)
        replies = [e for e in events if e.kind == "reply"]
        calls = [e for e in events if e.kind == "tool_call"]
        self.assertEqual(replies[0].text, long_reply)
        self.assertEqual(replies[0].flags & 4, 0)
        self.assertIn(long_args, calls[0].text)
        self.assertEqual(calls[0].flags & 4, 0)

    def test_retrieval_block_in_a_prompt_is_flagged(self) -> None:
        events, _ = run_codex([codex_meta(), user_msg(1, RETRIEVAL_HINT)])
        self.assertTrue(events)
        for event in events:
            self.assertEqual(event.flags & 1, 1)


class ClaudeRecordTests(unittest.TestCase):
    """Muninn keeps Claude tool results, thinking and attachments."""

    def test_full_tool_result_is_one_tool_output_event(self) -> None:
        big = big_text()
        records = [
            bash("cat big.txt", "toolu_9"),
            claude_rec("user", [tool_result("toolu_9", big)]),
        ]
        found = outputs(run_claude(records))
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].text, big)
        self.assertEqual(found[0].tag, "Bash")
        self.assertEqual(found[0].call_id, "toolu_9")

    def test_failed_result_is_a_tool_output_with_its_call_id(self) -> None:
        failed = "Exit code 1\nsomething broke"
        records = [
            bash("make", "toolu_9"),
            claude_rec("user", [tool_result("toolu_9", failed, True)]),
        ]
        events = run_claude(records)
        self.assertEqual(events[0].call_id, "toolu_9")
        found = outputs(events)
        self.assertEqual(
            [(e.text, e.call_id) for e in found], [(failed, "toolu_9")]
        )
        blocks = [text_block("line one"), text_block("line two")]
        two = claude_rec("user", [tool_result("t1", blocks, True)])
        self.assertEqual(
            [e.text for e in outputs(run_claude([two]))],
            ["line one\nline two"],
        )

    def test_image_result_keeps_text_and_leaves_out_the_data(self) -> None:
        image = {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/png",
                "data": IMAGE_DATA,
            },
        }
        content = [text_block(f"caption {WORD}"), image]
        records = [
            bash("show image", "toolu_9"),
            claude_rec("user", [tool_result("toolu_9", content)]),
        ]
        found = outputs(run_claude(records))
        self.assertEqual(len(found), 1)
        self.assertIn(f"caption {WORD}", found[0].text)
        self.assertIn("[image]", found[0].text)
        self.assertNotIn(IMAGE_DATA, found[0].text)

    def test_output_of_a_muninn_bash_call_is_not_kept(self) -> None:
        records = [
            bash("muninn search zebra", "toolu_9"),
            claude_rec("user", [tool_result("toolu_9", WORD)]),
        ]
        self.assertEqual(outputs(run_claude(records)), [])
        records = [
            bash("cat notes.txt", "toolu_8"),
            claude_rec("user", [tool_result("toolu_8", WORD)]),
        ]
        self.assertEqual(len(outputs(run_claude(records))), 1)

    def test_thinking_block_is_a_reasoning_event(self) -> None:
        thinking = {
            "type": "thinking",
            "thinking": f"hmm {WORD}",
            "signature": "SIGNATUREDATA",
        }
        record = claude_rec("assistant", [thinking, text_block("answer")])
        events = run_claude([record])
        found = [e for e in events if e.kind == "reasoning"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].role, "assistant")
        self.assertIn(f"hmm {WORD}", found[0].text)
        self.assertNotIn("SIGNATUREDATA", found[0].text)
        self.assertIn("answer", [e.text for e in events if e.kind == "reply"])

    def test_attachment_record_is_a_harness_event(self) -> None:
        value: dict[str, object] = {
            "type": "hook_additional_context",
            "content": [f"context {WORD}"],
            "hookName": "SessionStart",
        }
        events = run_claude([attachment(value)])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, "harness")
        self.assertEqual(events[0].tag, "hook_additional_context")
        self.assertIn(f"context {WORD}", events[0].text)

    def test_queued_text_of_another_origin_is_a_harness_event(self) -> None:
        record = queued_attachment(f"notice {WORD}", origin="task")
        events = run_claude([record])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, "harness")
        self.assertIn(f"notice {WORD}", events[0].text)

    def test_attachment_with_the_retrieval_hint_is_flagged(self) -> None:
        value: dict[str, object] = {
            "type": "hook_additional_context",
            "content": [RETRIEVAL_HINT],
        }
        events = run_claude([attachment(value)])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, "harness")
        self.assertEqual(events[0].flags & 1, 1)


if __name__ == "__main__":
    unittest.main()
