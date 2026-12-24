"""An erase of a prompt and the label that Claude Code writes for it.

Synthetic rollouts and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import json
import unittest
import zlib
from contextlib import closing
from pathlib import Path
from unittest import mock

from muninn import erase, scrub, store, store_text
from muninn.erase_residue import residue_scan
from muninn.raw_spans import prompt_label, prompt_labels
from muninn.tombstones import require_current_tombstones
from tests.classify_claude_support import MAIN, SESSION, claude_rec
from tests.classify_support import reply, user_msg
from tests.cli_support import CliCase
from tests.erase_support import EraseCase
from tests.ingest_support import Record, rollout
from tests.test_erase_copies import A, head
from tests.test_erase_inplace import CUT, LONG, MARK, REF, last, many

FORK = A[:-1] + ("0" if A[-1] != "0" else "1")

# The unit 200 is the first half of an emoji.
EMOJI = "secret " * 28 + "abc" + "\U0001f600" * 9


class OpenChatTests(EraseCase):
    """Claude Code writes the label of a prompt again after an erase."""

    def start(self, *records: Record) -> Path:
        """Write one Claude chat and ingest it."""
        path = self.write(MAIN, list(records), root="claude-projects")
        self.run_ingest()
        return path

    def labels(self) -> list[str]:
        """Return the labels of the chat, in the order of its lines."""
        rows = self.conn.execute(
            "SELECT r.body FROM source_line l JOIN raw_line r"
            " ON r.id = l.raw_id ORDER BY l.line"
        )
        found = [json.loads(zlib.decompress(row[0])) for row in rows]
        return [r["lastPrompt"] for r in found if "lastPrompt" in r]

    def more(self, path: Path, *records: Record) -> list[str]:
        """Add lines to the chat, ingest them and return the labels."""
        self.append(path, list(records))
        self.run_ingest()
        return self.labels()

    def erased_labels(self, text: str, label: str | None = None) -> None:
        """Erase a prompt, then add its label two times and read again."""
        first = last(label or prompt_label(text))
        path = self.start(claude_rec("user", text))
        self.erase(event_ref=f"claude:{SESSION}:1.1")
        want = [MARK, "other words", MARK]
        self.assertEqual(
            self.more(path, first, last("other words"), first), want
        )
        self.bump(path)
        self.run_ingest(full=True)
        self.assertEqual(self.labels(), want)

    def test_a_cut_label_after_the_erase_has_no_text(self) -> None:
        """No label was there at the time of the erase."""
        self.erased_labels(LONG)

    def test_a_short_label_after_the_erase_has_no_text(self) -> None:
        """The label has a space for the line end."""
        self.assertEqual(prompt_label(" fix\nit  so "), "fix it  so")
        self.erased_labels("fix\nit")

    def test_a_label_counts_the_units_of_javascript(self) -> None:
        """One emoji is two units, so the label has 100 of them."""
        text = "\U0001f600" * 150
        self.assertEqual(prompt_label(text), text[:100] + "\u2026")
        self.erased_labels(text)

    def half_emoji(
        self, prompt: str, label: str, match: str | None = None
    ) -> None:
        """Erase a prompt with a cut label, then add the label again."""
        path = self.start(claude_rec("user", prompt), last(label))
        ref = None if match else f"claude:{SESSION}:1.1"
        out = self.erase(event_ref=ref, match=match)
        self.assertEqual((out["scrubbed_lines"], out["residue"]), (1, 0))
        again = {**last(label), "leafUuid": "u-2"}
        self.assertEqual(self.more(path, again), [MARK, MARK])
        self.bump(path)
        self.run_ingest(full=True)
        self.assertEqual(self.labels(), [MARK, MARK])

    def test_a_label_at_the_limit_ends_in_half_an_emoji(self) -> None:
        """The cut is between the two units of the emoji."""
        label = prompt_label(EMOJI)
        self.assertEqual(label[-2:], "\ud83d\u2026")
        self.half_emoji(EMOJI, label)

    def test_a_shorter_label_ends_in_half_an_emoji(self) -> None:
        """A different version of Claude Code can cut the prompt there."""
        label = EMOJI[:199] + "\ud83d\u2026"
        prompt = "more " + EMOJI
        self.half_emoji(prompt, "more " + label)

    def test_a_match_finds_a_label_with_half_an_emoji(self) -> None:
        """The selector is the full prompt."""
        prompt = "more " + EMOJI
        label = "more " + EMOJI[:199] + "\ud83d\u2026"
        self.half_emoji(prompt, label, match=prompt)

    def test_a_scrub_finds_a_label_with_half_an_emoji(self) -> None:
        """The two cuts go, with one command."""
        prompt = "more " + EMOJI
        label = "more " + EMOJI[:199] + "\ud83d\u2026"
        self.start(claude_rec("user", prompt), last(label))
        out = scrub.scrub(
            self.conn, home=self.home, text=prompt, yes=True, env=self.env
        )
        self.assertEqual((self.labels(), out["residue"]), ([MARK], 0))

    def test_half_an_emoji_does_not_hide_a_kept_prompt(self) -> None:
        """Two prompts have different emoji after the same start."""
        label = prompt_label(EMOJI)
        self.start(
            claude_rec("user", EMOJI),
            claude_rec("user", EMOJI.replace("\U0001f600", "\U0001f601")),
            last(label),
        )
        scrub.scrub(
            self.conn, home=self.home, text=EMOJI, yes=True, env=self.env
        )
        self.assertEqual(self.labels(), [label])

    def test_an_erase_keeps_the_label_of_a_kept_prompt(self) -> None:
        """The label is not the one that the rule gives."""
        label = EMOJI[:199] + "\ud83d\u2026"
        prompt = "more " + EMOJI
        self.start(
            claude_rec("user", prompt),
            claude_rec("user", prompt.replace("\U0001f600", "\U0001f601")),
            last("more " + label),
        )
        self.erase(event_ref=f"claude:{SESSION}:1.1")
        self.assertEqual(self.labels(), ["more " + label])

    def test_a_short_label_of_a_kept_prompt_stays(self) -> None:
        """Two prompts differ only in the white space."""
        self.start(
            claude_rec("user", "fix\nit"),
            claude_rec("user", "fix it"),
            last("fix it"),
        )
        self.erase(event_ref=f"claude:{SESSION}:1.1")
        self.assertEqual(self.labels(), ["fix it"])

    def test_a_label_without_the_tags_of_pasted_text(self) -> None:
        """Claude Code can leave the tags out of the label."""
        text = (
            'see:\n\n<pasted_content id="1">\nsecret words\n</pasted_content>'
        )
        self.assertIn("see:secret words", prompt_labels(text))
        more = prompt_labels(text.replace("see:", "see:\n"))
        self.assertIn("see: secret words", more)
        self.erased_labels(text, "see:secret words")

    def test_a_label_of_a_command(self) -> None:
        """It has only the name and the arguments."""
        text = (
            "<command-message>go</command-message>\n"
            "<command-name>/go</command-name>\n"
            "<command-args>secret words</command-args>"
        )
        self.erased_labels(text, "/go secret words")

    def test_a_label_that_was_there_comes_again(self) -> None:
        """The rule gives a different label, and the chat has this one."""
        path = self.start(claude_rec("user", LONG), last(CUT[:120] + "\u2026"))
        self.erase(event_ref=f"claude:{SESSION}:1.1")
        label = {**last(CUT[:120] + "\u2026"), "leafUuid": "u-2"}
        again = self.more(path, label)
        self.assertEqual(again, [MARK, MARK])

    def test_a_replay_after_a_crash_knows_the_label(self) -> None:
        """The tombstones of the plan come before the erase itself."""
        path = self.start(claude_rec("user", LONG))
        with (
            mock.patch.object(erase, "_commit", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.erase(event_ref=f"claude:{SESSION}:1.1")
        erase.reapply_tombstones(self.conn, self.home)
        require_current_tombstones(self.conn, self.home)
        self.assertEqual(self.more(path, last(prompt_label(LONG))), [MARK])
        self.assertEqual(residue_scan(self.home, [b"quoted"]), [])

    def test_a_copy_before_the_new_prompt_has_no_text(self) -> None:
        """Muninn reads in line order and cannot know the next line."""
        path = self.start(claude_rec("user", LONG))
        self.erase(event_ref=f"claude:{SESSION}:1.1")
        copy = {"type": "queue-operation", "content": LONG}
        self.append(path, [copy, claude_rec("user", LONG), copy])
        for full in (False, True):
            self.run_ingest(full=full)
            rows = [
                json.loads(store_text.archived(self.conn, 1, n) or b"")
                for n in (2, 4)
            ]
            self.assertEqual([r["content"] for r in rows], [MARK, LONG])
            self.bump(path)

    def test_a_repeated_prompt_without_its_outer_space(self) -> None:
        """A request line has the prompt without the last line end."""
        path = self.start(claude_rec("user", LONG + "\n"))
        self.erase(event_ref=f"claude:{SESSION}:1.1")
        line = {"type": "api-request-blob", "sessionId": SESSION}
        self.append(path, [{**line, "text": LONG}])
        self.run_ingest()
        rows = b"".join(b for _, b in store_text.raw_lines(self.conn))
        self.assertNotIn(b"quoted", rows)
        self.assertIn(MARK.encode(), rows)
        self.assertEqual(residue_scan(self.home, [b"quoted"]), [])

    def test_a_line_that_is_no_json_object(self) -> None:
        """A list line and a string line hold the prompt too."""
        path = self.start(claude_rec("user", LONG))
        with path.open("a", encoding="utf-8") as handle:
            for line in ([LONG, "other words"], f"start {LONG} end"):
                handle.write(json.dumps(line) + "\n")
        self.bump(path)
        self.run_ingest()
        out = self.erase(event_ref=f"claude:{SESSION}:1.1")
        self.assertEqual((out["scrubbed_lines"], out["residue"]), (2, 0))
        self.bump(path)
        for full in (False, True):
            self.run_ingest(full=full)
            rows = [
                json.loads(store_text.archived(self.conn, 1, n) or b"")
                for n in (2, 3)
            ]
            self.assertEqual(rows[0], [MARK, "other words"])
            self.assertNotIn("quoted", rows[1])

    def test_a_tool_output_does_not_keep_a_label(self) -> None:
        """Only a prompt can have a label."""
        output = {"type": "tool_result", "tool_use_id": "t", "content": LONG}
        path = self.start(
            claude_rec("user", LONG), claude_rec("user", [output])
        )
        self.erase(event_ref=f"claude:{SESSION}:1.1")
        self.assertEqual(self.count("SELECT count(*) FROM event"), 1)
        self.assertEqual(self.more(path, last(prompt_label(LONG))), [MARK])

    def test_a_new_line_with_an_event_does_not_change(self) -> None:
        """Its event has other words, and a different field has the text."""
        path = self.start(claude_rec("user", LONG))
        self.erase(event_ref=f"claude:{SESSION}:1.1")
        line = {**claude_rec("user", "new words"), "note": {"text": LONG}}
        self.append(path, [line])
        self.run_ingest()
        body = store_text.archived(self.conn, 1, 2) or b""
        self.assertEqual(json.loads(body), line)

    def test_a_label_of_a_prompt_that_is_there_stays(self) -> None:
        """The prompt has the same start, or the user typed it again."""
        path = self.start(claude_rec("user", LONG))
        self.erase(event_ref=f"claude:{SESSION}:1.1")
        label = prompt_label(LONG)
        again = claude_rec("user", LONG + "with a different end")
        self.assertEqual(self.more(path, again, last(label)), [label])

    def test_a_label_in_a_different_chat_stays(self) -> None:
        """The erase is for one chat and its forks."""
        self.start(claude_rec("user", LONG))
        self.erase(event_ref=f"claude:{SESSION}:1.1")
        first = {**claude_rec("user", "hello"), "sessionId": "sess-2"}
        label = {**last(prompt_label(LONG)), "sessionId": "sess-2"}
        self.write(
            "-work-repo/sess-2.jsonl", [first, label], root="claude-projects"
        )
        self.run_ingest()
        self.assertEqual(self.labels(), [prompt_label(LONG)])

    def test_the_dry_run_counts_the_tombstone_of_the_label(self) -> None:
        """For the line, its text, the label and the text without space."""
        self.start(claude_rec("user", LONG))
        ref = f"claude:{SESSION}:1.1"
        out = self.erase(event_ref=ref, dry_run=True)
        self.erase(event_ref=ref)
        rows = self.count("SELECT count(*) FROM tombstone")
        self.assertEqual((out["tombstones"], rows), (4, 4))


class OpenCodexChatTests(EraseCase):
    """Codex repeats the messages in a summary line after an erase."""

    def test_a_summary_after_the_erase_has_no_erased_text(self) -> None:
        """A kept message and a word in a different field stay."""
        path = self.write(
            rollout(A),
            [head(), user_msg(1, LONG), reply(2, "kept words"), reply(3, "x")],
        )
        self.run_ingest()
        self.erase(event_ref=REF)
        self.erase(event_ref=f"codex:{A}:4.1")
        line = {**many(LONG, "kept words", "x"), "mode": "x"}
        line = {**line, "note": {"text": "x "}}
        rest = {"mode": "x", "note": {"text": MARK}}
        self.append(path, [line, user_msg(5, LONG), line])
        for full in (False, True):
            self.run_ingest(full=full)
            source = self.need_source(A)["id"]
            bodies = [
                json.loads(store_text.archived(self.conn, source, n) or b"")
                for n in (5, 7)
            ]
            self.assertEqual(
                bodies,
                [
                    {**many(MARK, "kept words", MARK), **rest},
                    {**many(LONG, "kept words", MARK), **rest},
                ],
            )
            self.bump(path)

    def test_a_summary_in_a_fork_has_no_erased_text(self) -> None:
        """The fork uses the tombstones of its parent."""
        self.write(rollout(A), [head(), user_msg(1, LONG)])
        fork = self.write(
            rollout(FORK), [head(FORK, A), reply(2, "fork words")]
        )
        self.run_ingest()
        self.erase(event_ref=REF)
        self.append(fork, [many(LONG, "fork words")])
        self.run_ingest()
        body = store_text.archived(self.conn, self.need_source(FORK)["id"], 3)
        self.assertEqual(json.loads(body or b""), many(MARK, "fork words"))


class MovedChatTests(CliCase):
    """The tombstone of a label is there after each move of the store."""

    def run_command(self, *argv: str) -> dict[str, object]:
        """Run one command and check its exit code."""
        code, out, _ = self.muninn(*argv)
        self.assertEqual(code, 0, out)
        return out

    def archive(self) -> bytes:
        """Return all archived raw lines."""
        with closing(store.connect_ro(store.db_path(self.home))) as conn:
            return b"".join(b for _, b in store_text.raw_lines(conn))

    def test_each_new_label_has_no_text(self) -> None:
        """A rebuild, a full read and an import come before a new label."""
        label = last(prompt_label(LONG))
        path = self.write(
            MAIN,
            [claude_rec("user", LONG), label, claude_rec("assistant", "ok")],
            root="claude-projects",
        )
        self.run_command("ingest")
        out = self.run_command(
            "erase", "--event", f"claude:{SESSION}:1.1", "--yes"
        )
        self.assertEqual((out["scrubbed_lines"], out["residue"]), (1, 0))
        bundle = str(self.tmp / "b")
        queue = {"type": "queue-operation", "content": LONG}
        for step in (
            ("ingest",),
            ("rebuild",),
            ("ingest", "--full"),
            ("export", "--to", bundle),
            ("import", bundle),
            ("ingest", "--full"),
        ):
            with self.subTest(step[0]):
                if step[0] == "import":
                    self.home = self.tmp / "other"
                    self.env["MUNINN_HOME"] = str(self.home)
                self.append(path, [label, queue])
                self.run_command(*step)
                self.run_command("ingest")
                self.assertNotIn(b"quoted", self.archive())
        # Equal lines are in the archive one time.
        self.assertEqual(self.archive().count(MARK.encode()), 2)
        self.assertEqual(residue_scan(self.home, [b"quoted"]), [])


class ShortPromptTests(EraseCase):
    """A short prompt with a line end, and its label with a space."""

    def changed(
        self, event_ref: str | None = None, match: str | None = None
    ) -> None:
        """Erase the prompt, and look for its words in the archive."""
        prompt = user_msg(1, "zqshortqz two\nlines")
        label = last("zqshortqz two lines")
        self.write(rollout(A), [head(), prompt, label])
        self.run_ingest()
        out = self.erase(event_ref=event_ref, match=match)
        self.assertEqual((out["scrubbed_lines"], out["residue"]), (1, 0))
        bodies = b"".join(b for _, b in store_text.raw_lines(self.conn))
        self.assertNotIn(b"zqshortqz", bodies)

    def test_an_event_erase_changes_the_label(self) -> None:
        """The label is not equal to the prompt."""
        self.changed(event_ref=REF)

    def test_a_match_erase_changes_the_label(self) -> None:
        """The matched words are in the prompt, not in the label."""
        self.changed(match="two\nlines")

    def test_the_label_is_residue_if_the_erase_misses_it(self) -> None:
        """The check after the erase finds it too."""
        label = last("zqshortqz two lines")
        prompt = user_msg(1, "zqshortqz two\nlines")
        self.write(rollout(A), [head(), prompt, label])
        self.run_ingest()
        with mock.patch.object(erase, "apply_changes"):
            out = self.erase(event_ref=REF)
        self.assertEqual(out["residue"], ["raw_line:1"])


if __name__ == "__main__":
    unittest.main()
