"""Check which items Muninn keeps and who sees which text."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from muninn import hook
from tests.ingest_support import BASE, TID, rollout
from tests.learner_run_support import ROOT, LearnerRunCase, item, ref
from tests.test_classify import reply, user_msg

OWNER = "plz alwasy use zebra storge for this projct, no sqlite blobs"
SENTENCE = "Always use zebra storage for this project."
QUOTE = "alwasy use zebra storge"
ASKED = "Shall I use pytest for the zebra tests?"


class KeptItemTests(LearnerRunCase):
    """An item needs an exact quote from an owner message of the part."""

    def learn(self, *items: dict[str, object]) -> None:
        """Learn one short session with the given model items."""
        self.set_plan(items=list(items))
        self.queue(OWNER, "I will do that.")
        self.drain()

    def state(self) -> str:
        """Return the state of the only request."""
        return str(self.value("SELECT state FROM review_request"))

    def test_item_is_saved_with_its_sentence_and_proof(self) -> None:
        self.learn(item(SENTENCE, 2, QUOTE))
        self.assertEqual(self.sentences(), [SENTENCE])
        view = self.known()[0]
        self.assertEqual(view["body"]["kind"], "decision")
        code, shown, _ = self.muninn("know", "show", view["id"])
        self.assertEqual(code, 0, shown)
        self.assertEqual(
            [source["ref"] for source in shown["evidence_sources"]],
            [ref(2)],
        )
        code, proof, _ = self.muninn("know", "show", "--proof", view["id"])
        self.assertEqual(code, 0, proof)
        self.assertIn(OWNER, json.dumps(proof))
        self.assertNotIn(SENTENCE, json.dumps(proof))
        self.assertEqual(len(self.runs()), 1)

    def test_agents_see_the_sentence_and_not_the_message(self) -> None:
        self.learn(item(SENTENCE, 2, QUOTE))
        seen: dict[str, str] = {}
        for argv in (
            ("know", "context"),
            ("know", "search", "zebra"),
            ("know", "context", "--page", "1"),
        ):
            code, out, _ = self.muninn(*argv)
            self.assertEqual(code, 0, out)
            seen[" ".join(argv)] = json.dumps(out)
        code, found, _ = self.muninn("search", "zebra")
        self.assertEqual(code, 0, found)
        seen["search knowledge"] = json.dumps(found["knowledge"])
        start = hook.session_start(
            {
                "hook_event_name": "SessionStart",
                "cwd": str(self.repo),
                "session_id": "s",
                "source": "startup",
            },
            "claude",
            {"MUNINN_HOME": str(self.home)},
        )
        seen["session start"] = json.dumps(start)
        for path, text in seen.items():
            with self.subTest(path=path):
                self.assertIn(SENTENCE, text)
                self.assertNotIn("alwasy", text)
        recall = hook.prompt_submit(
            {
                "hook_event_name": "UserPromptSubmit",
                "cwd": str(self.repo),
                "session_id": "s",
                "prompt": "how should we choose zebra storage here",
            },
            "claude",
            {"MUNINN_HOME": str(self.home)},
        )
        self.assertIn(SENTENCE, json.dumps(recall))

    def test_quote_that_is_not_in_the_message_is_refused(self) -> None:
        self.learn(
            item("Not quoted.", 2, "always use zebra storage"),
            item(SENTENCE, 2, QUOTE),
        )
        self.assertEqual(self.sentences(), [SENTENCE])
        self.assertEqual(self.state(), "completed")

    def test_empty_quote_is_refused(self) -> None:
        self.learn(item("No quote.", 2, "  "), item(SENTENCE, 2, QUOTE))
        self.assertEqual(self.sentences(), [SENTENCE])

    def test_assistant_message_is_not_owner_words(self) -> None:
        self.learn(
            item("You will do that.", 3, "I will do that."),
            item(SENTENCE, 2, QUOTE),
        )
        self.assertEqual(self.sentences(), [SENTENCE])

    def test_secret_in_a_sentence_is_redacted(self) -> None:
        self.learn(item("Set password=zebrahunter2 in CI.", 2, QUOTE))
        self.assertEqual(
            self.sentences(), ["Set password=[redacted:secret] in CI."]
        )

    def test_message_erased_during_the_run_gives_no_item(self) -> None:
        self.second_part(erase=ref(4))
        self.drain()
        self.assertEqual((self.tmp / "erased.txt").read_text(), "0")
        self.assertEqual(self.stored(), ["Use zebra storage."])

    def test_erase_of_an_uncited_part_line_drops_the_answer(self) -> None:
        self.second_part(erase=ref(5))
        self.drain()
        self.assertEqual((self.tmp / "erased.txt").read_text(), "0")
        self.assertEqual(self.stored(), ["Use zebra storage."])

    def test_message_of_another_session_is_refused(self) -> None:
        self.write(
            rollout(BASE),
            [self.meta(BASE), user_msg(1, "foreign wish"), reply(2, "ok")],
        )
        self.run_ingest()
        self.learn(
            item("Foreign rule.", 2, "foreign wish", tid=BASE),
            item(SENTENCE, 2, QUOTE),
        )
        self.assertEqual(len(self.runs()), 1)
        self.assertEqual(self.sentences(), [SENTENCE])

    def test_unlabelled_user_message_is_not_owner_words(self) -> None:
        self.set_plan(
            items=[
                item("Relayed rule.", 3, "relayed rule"),
                item(SENTENCE, 2, QUOTE),
            ]
        )
        self.queue_records(
            [
                user_msg(1, OWNER),
                user_msg(2, "relayed rule", provenance=None),
            ]
        )
        self.drain()
        self.assertEqual(self.sentences(), [SENTENCE])
        self.assertEqual(self.refs(self.runs()[0]), {ref(2)})

    def test_message_of_an_earlier_part_is_refused(self) -> None:
        self.set_plan(items=[])
        path = self.queue(OWNER, "I will do that.")
        self.drain()
        self.append(path, [user_msg(3, "use tabs"), reply(4, "ok")])
        self.run_ingest()
        self.set_plan(
            items=[
                item("Old rule.", 2, QUOTE),
                item("Use tabs.", 4, "use tabs"),
            ]
        )
        self.drain()
        self.assertEqual(self.sentences(), ["Use tabs."])

    def test_one_refused_item_keeps_the_others(self) -> None:
        self.learn(
            item("Bad one.", 2, "not there"),
            item(SENTENCE, 2, QUOTE),
            item("Two\nlines.", 2, QUOTE),
            item(" ", 2, QUOTE),
        )
        self.assertEqual(self.sentences(), [SENTENCE])

    def test_answer_with_a_bad_shape_is_rejected(self) -> None:
        self.set_plan(answer={"notes": []})
        self.queue(OWNER, "I will do that.")
        self.drain()
        self.assertEqual(self.state(), "failed")
        self.assertEqual(
            self.value("SELECT error_code FROM review_attempt"),
            "rejected_validation",
        )
        self.assertEqual(len(self.runs()), 1)

    def test_agreement_keeps_the_reply_before_it_in_the_proof(self) -> None:
        self.set_plan(items=[item("Use pytest.", 4, "yes", context=3)])
        self.queue("set up tests", ASKED, "yes")
        self.drain()
        self.assertEqual(self.sentences(), ["Use pytest."])
        ident = self.known()[0]["id"]
        code, proof, _ = self.muninn("know", "show", "--proof", ident)
        self.assertEqual(code, 0, proof)
        self.assertIn(ASKED, json.dumps(proof))
        self.assertIn("yes", json.dumps(proof))

    def test_reply_that_is_not_directly_before_is_refused(self) -> None:
        self.set_plan(
            items=[
                item("Use pytest.", 6, "yes", context=3),
                item("Set up tests.", 2, "set up tests"),
            ]
        )
        self.queue("set up tests", ASKED, "wait", "waiting", "yes")
        self.drain()
        self.assertEqual(self.sentences(), ["Set up tests."])

    def test_erase_of_the_message_removes_the_item(self) -> None:
        self.learn(item(SENTENCE, 2, QUOTE))
        self.assertEqual(self.sentences(), [SENTENCE])
        code, out, _ = self.muninn("erase", "--event", ref(2), "--yes")
        self.assertEqual(code, 0, out)
        code, context, _ = self.muninn("know", "context")
        self.assertEqual(code, 0, context)
        self.assertNotIn(SENTENCE, json.dumps(context))


class RunTests(LearnerRunCase):
    """The run is a headless program that reads through Muninn only."""

    def test_prompt_names_the_owner_messages_without_their_text(self) -> None:
        self.queue(OWNER, "I will do that.", "second zebra wish", "ok")
        self.drain()
        run = self.runs()[0]
        self.assertEqual(self.refs(run), {ref(2), ref(4)})
        self.assertIn(TID, run["prompt"])
        self.assertNotIn("alwasy", run["prompt"])
        self.assertNotIn("second zebra wish", run["prompt"])
        self.assertIn(str(ROOT / "bin" / "muninn"), run["prompt"])
        for command in ("session", "open", "search", "quote-check"):
            self.assertIn(command, run["prompt"])

    def test_claude_may_run_the_read_commands_only(self) -> None:
        self.queue(OWNER, "I will do that.")
        self.drain()
        run = self.runs()[0]
        argv = run["argv"]
        launcher = str(ROOT / "bin" / "muninn")
        schema = argv[argv.index("--json-schema") + 1]
        settings = argv[argv.index("--settings") + 1]
        self.assertIn("PreToolUse", json.loads(settings)["hooks"])
        allowed = [
            f"Bash({launcher} {command}:*)"
            for command in ("session", "open", "search", "quote-check")
        ]
        self.assertEqual(
            argv,
            [
                "-p",
                "--json-schema",
                schema,
                "--output-format",
                "json",
                "--tools",
                "Bash",
                "--allowedTools",
                *allowed,
                "--strict-mcp-config",
                "--mcp-config",
                '{"mcpServers":{}}',
                "--setting-sources",
                "",
                "--settings",
                settings,
                "--no-session-persistence",
                "--disable-slash-commands",
                "--model",
                "sonnet",
                "--effort",
                "low",
            ],
        )
        self.assert_item_schema(run["schema"])

    def assert_item_schema(self, schema: Any) -> None:
        """Require a closed schema of a list of five-field items."""
        self.assertEqual(schema["type"], "object")
        self.assertEqual(list(schema["properties"]), ["items"])
        self.assertEqual(schema["required"], ["items"])
        self.assertIs(schema["additionalProperties"], False)
        listed = schema["properties"]["items"]
        self.assertEqual(listed["type"], "array")
        entry = listed["items"]
        if "$ref" in entry:
            entry = schema["$defs"][entry["$ref"].rsplit("/", 1)[1]]
        fields = ["context_ref", "kind", "quote", "ref", "sentence"]
        self.assertEqual(sorted(entry["properties"]), fields)
        self.assertEqual(sorted(entry["required"]), fields)
        self.assertIs(entry["additionalProperties"], False)

    def test_read_command_of_the_run_reads_the_learner_store(self) -> None:
        self.set_plan(open_ref=ref(2))
        self.queue(OWNER, "I will do that.")
        os.environ.pop("MUNINN_HOME")
        self.drain()
        opened = json.loads((self.tmp / "opened.json").read_text())
        self.assertEqual(opened["text"], OWNER)

    def test_search_from_the_run_folder_finds_the_session(self) -> None:
        launcher = str(ROOT / "bin" / "muninn")
        flags = ["--session", TID, "--all-projects"]
        self.set_plan(search=[launcher, "search", "zebra", *flags])
        self.queue(OWNER, "I will do that.")
        self.drain()
        given = " ".join([launcher, "search", "WORDS", *flags])
        self.assertIn(given, self.runs()[0]["prompt"])
        found = json.loads((self.tmp / "searched.json").read_text())
        self.assertTrue(found["hits"], found)

    def refused_codex_event(self, kind: str) -> None:
        """Require that a Codex run with this event saves nothing."""
        self.second_part(extra=kind)
        self.provider("codex")
        self.drain()
        self.assertEqual(self.sentences(), ["Use zebra storage."])
        self.assertEqual(
            self.value(
                "SELECT count(*) FROM review_attempt "
                "WHERE error_code='rejected_validation'"
            ),
            1,
        )

    def test_codex_run_with_an_mcp_call_is_refused(self) -> None:
        self.refused_codex_event("mcp_tool_call")

    def test_codex_run_with_a_web_search_is_refused(self) -> None:
        self.refused_codex_event("web_search")

    def test_codex_run_with_a_file_change_is_refused(self) -> None:
        self.refused_codex_event("file_change")

    def test_codex_run_with_tool_use_saves_items(self) -> None:
        self.set_plan(items=[item(SENTENCE, 2, QUOTE)])
        self.queue(OWNER, "I will do that.")
        self.provider("codex")
        self.drain()
        self.assertEqual(self.sentences(), [SENTENCE])
        run = self.runs()[0]
        argv = run["argv"]
        work = argv[argv.index("-C") + 1]
        named = argv[argv.index("--output-schema") + 1]
        self.assertFalse(Path(named).is_relative_to(work), named)
        self.assertEqual(Path(work).resolve(), Path(run["cwd"]).resolve())
        self.assertEqual(
            argv,
            [
                "exec",
                "--ephemeral",
                "--ignore-user-config",
                "--ignore-rules",
                "--sandbox",
                "read-only",
                "--skip-git-repo-check",
                "-C",
                work,
                "--output-schema",
                named,
                "--json",
                "--model",
                "sonnet",
                "-c",
                "model_reasoning_effort=low",
                "-c",
                'web_search="disabled"',
                "-c",
                "sandbox_workspace_write.network_access=false",
                "-",
            ],
        )
        self.assert_item_schema(run["schema"])
