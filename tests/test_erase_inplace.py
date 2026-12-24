"""One erase also changes the erased text in the raw lines that stay.

Synthetic rollouts and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import json
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from muninn import erase, scrub, scrub_spans, store, store_text
from tests.classify_support import codex_meta, reply, user_msg
from tests.cli_support import CliCase
from tests.erase_support import EraseCase
from tests.ingest_support import Record, rollout
from tests.test_erase_copies import FORK, A, head

LONG = 'one "quoted"\nline \U0001f600 caf\u00e9 \\ of words ' * 8
NEXT = "a different message with its own words " * 4
CUT = " ".join(LONG.split())[:200]
REF = f"codex:{A}:2.1"
MARK = "[scrubbed]"


def many(*texts: str) -> Record:
    """Make one line with no event that repeats some messages."""
    return {
        "type": "compacted",
        "payload": {"replacement_history": [{"text": t} for t in texts]},
    }


def last(text: str) -> Record:
    """Make the line that Claude Code writes for the last prompt."""
    return {"type": "last-prompt", "lastPrompt": text, "leafUuid": "u-1"}


class InPlaceTests(EraseCase):
    """Lines with no event that hold erased text and other data."""

    def load(self, *records: Record, thread: str = A) -> Path:
        """Write one rollout and ingest it."""
        path = self.write(rollout(thread), list(records))
        self.run_ingest()
        return path

    def line(self, number: int, thread: str = A) -> dict[str, object]:
        """Return one archived line."""
        source = self.need_source(thread)["id"]
        body = store_text.archived(self.conn, source, number)
        assert body is not None
        record: dict[str, object] = json.loads(body)
        return record

    def bodies(self) -> list[bytes]:
        """Return all archived raw lines."""
        return sorted(b for _, b in store_text.raw_lines(self.conn))

    def full(self, path: Path) -> None:
        """Read a changed file again from its start."""
        self.bump(path)
        self.run_ingest(full=True)

    def test_a_cut_prompt_loses_its_text_and_stays(self) -> None:
        """The dry run gives the same counts, and no tombstone is added."""
        cuts = [CUT + "\u2026", CUT, " ".join(LONG.split())]
        self.load(head(), user_msg(1, LONG), *map(last, cuts))
        dry = self.erase(event_ref=REF, dry_run=True)
        out = self.erase(event_ref=REF)
        for answer in (dry, out):
            self.assertEqual(answer["scrubbed_lines"], 3)
            self.assertEqual(answer["lines"], 1)
        self.assertEqual(out["residue"], 0)
        for number in (3, 4, 5):
            self.assertEqual(self.line(number), last(MARK))
        self.assertEqual(
            self.count("SELECT count(*) FROM tombstone WHERE line > 2"), 0
        )

    def test_a_short_prompt_is_found_without_its_line_ends(self) -> None:
        """A different field with the same word does not change."""
        self.load(
            head(),
            user_msg(1, "fix\nit"),
            last("fix it"),
            user_msg(3, "queue"),
            {**last("queue"), "operation": "queue"},
        )
        self.erase(event_ref=REF)
        self.erase(event_ref=f"codex:{A}:4.1")
        self.assertEqual(self.line(3), last(MARK))
        self.assertEqual(self.line(5), {**last(MARK), "operation": "queue"})

    def test_only_the_erased_text_of_a_line_changes(self) -> None:
        """A long text also goes from the middle of a value."""
        self.load(head(), user_msg(1, LONG), many(f"a {LONG}z", NEXT, "one"))
        self.erase(event_ref=REF)
        self.assertEqual(self.line(3), many(f"a {MARK} z", NEXT, "one"))

    def test_the_text_of_a_kept_event_does_not_change(self) -> None:
        """Equal starts, a quotation, and the cut start of a quotation."""
        quote = f"you wrote {LONG}"
        cut = " ".join(quote.split())[:250]
        lines = [last(CUT), many(quote, LONG + "more"), last(cut)]
        self.load(
            head(),
            user_msg(1, LONG),
            *lines,
            user_msg(6, LONG + "more"),
            reply(7, quote),
        )
        out = self.erase(event_ref=REF)
        self.assertEqual((out["scrubbed_lines"], out["residue"]), (0, 0))
        self.assertEqual([self.line(n) for n in (3, 4, 5)], lines)

    def test_three_erases_and_a_full_read_give_the_same_line(self) -> None:
        """Each span counts from the start of the line of the provider."""
        path = self.load(
            head(),
            user_msg(1, LONG),
            user_msg(2, "words between"),
            reply(3, NEXT),
            many(LONG, "words between", NEXT, "the end"),
            {**many("words between", "the end"), "summary": LONG},
        )
        for number, count in ((3, 2), (2, 2), (4, 1)):
            out = self.erase(event_ref=f"codex:{A}:{number}.1")
            self.assertEqual(
                (out["scrubbed_lines"], out["residue"]), (count, 0)
            )
        self.assertEqual(self.line(5), many(MARK, MARK, MARK, "the end"))
        before = self.bodies()
        self.full(path)
        self.assertEqual((self.bodies(), self.events(A)), (before, []))

    def test_a_backfill_knows_an_erase_after_a_scrub(self) -> None:
        """The tombstone has the hash of the scrubbed line."""
        path = self.load(head(), {"note": "first words, then more words"})
        scrub.scrub(
            self.conn,
            home=self.home,
            text="first words",
            yes=True,
            env=self.env,
        )
        self.erase(match="more words")
        self.assertEqual(self.count("SELECT count(*) FROM source_line"), 1)
        self.conn.execute(
            "INSERT INTO raw_backfill(source_id) VALUES (?)",
            (self.need_source(A)["id"],),
        )
        self.append(path, [reply(3, "end")])
        self.run_ingest()
        self.assertEqual(self.count("SELECT count(*) FROM raw_backfill"), 0)
        self.assertEqual(self.count("SELECT count(*) FROM source_line"), 2)

    def test_a_backfill_and_a_rescan_keep_the_change(self) -> None:
        """A parent with no event of the message is not a safe source."""
        path = self.load(head(), many(LONG, "the end"))
        self.load(head(FORK, A), user_msg(2, LONG), thread=FORK)
        self.erase(event_ref=f"codex:{FORK}:2.1")
        self.assertEqual(self.line(2), many(MARK, "the end"))
        self.conn.execute(
            "INSERT INTO raw_backfill(source_id) VALUES (?)",
            (self.need_source(A)["id"],),
        )
        self.append(path, [reply(4, "later")])
        self.run_ingest()
        self.assertEqual(self.count("SELECT count(*) FROM raw_backfill"), 0)
        self.assertEqual(self.line(2), many(MARK, "the end"))

    def test_a_line_erased_after_a_change_stays_away(self) -> None:
        """The tombstone holds the hash of the changed line."""
        path = self.load(
            head(), user_msg(1, LONG), many(LONG, "zanzibar"), reply(4, "ok")
        )
        self.erase(event_ref=REF)
        self.erase(match="zanzibar")
        before = self.bodies()
        self.assertEqual(len(before), 2)
        self.full(path)
        self.assertEqual(self.bodies(), before)

    def test_a_match_erase_also_changes_the_cut_start(self) -> None:
        """The matched words are after the cut."""
        self.load(head(), user_msg(1, LONG + "zanzibar"), last(CUT))
        out = self.erase(match="zanzibar")
        self.assertEqual((out["scrubbed_lines"], out["residue"]), (1, 0))
        self.assertEqual(self.line(3), last(MARK))

    def test_a_session_erase_leaves_no_line(self) -> None:
        """All lines of the chat go, thus no line needs a change."""
        self.load(head(), user_msg(1, LONG), last(CUT), many(LONG, "end"))
        out = self.erase(session=A)
        self.assertEqual((out["scrubbed_lines"], out["residue"]), (0, 0))
        self.assertEqual(self.bodies(), [])

    def test_an_unrelated_chat_with_the_same_line_keeps_it(self) -> None:
        """The two chats share one archived line."""
        self.load(head(), user_msg(1, LONG), last(CUT))
        self.load(head(FORK), last(CUT), thread=FORK)
        out = self.erase(event_ref=REF)
        self.assertEqual((out["scrubbed_lines"], out["residue"]), (1, 0))
        self.assertEqual(self.line(3), last(MARK))
        self.assertEqual(self.line(2, FORK), last(CUT))

    def test_the_memories_of_that_part_stay(self) -> None:
        """A tombstone on the line would remove them."""
        self.load(head(), user_msg(1, LONG), last(CUT), reply(4, NEXT))
        self.note("kept guidance", A, 4)
        self.conn.commit()
        self.assertEqual(self.erase(event_ref=REF)["knowledge"], 0)

    def test_a_replay_after_a_crash_changes_the_lines(self) -> None:
        """The journal has the erase, and the store does not."""
        self.load(head(), user_msg(1, LONG), last(CUT), many(LONG, "end"))
        with (
            mock.patch.object(erase, "_commit", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.erase(event_ref=REF)
        self.assertEqual(self.line(3), last(CUT))
        self.conn.commit()
        erase.reapply_tombstones(self.conn, self.home)
        self.assertEqual(self.line(3), last(MARK))
        self.assertEqual(self.line(4), many(MARK, "end"))

    def test_a_replay_changes_a_copy_with_no_tombstone(self) -> None:
        """An older release wrote no tombstone for the second line."""
        self.load(head(), user_msg(1, LONG), many(LONG))
        plan = "muninn.erase_collect.collect_copies"
        with (
            mock.patch(plan),
            mock.patch.object(erase, "_commit", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.erase(event_ref=REF)
        erase.reapply_tombstones(self.conn, self.home)
        self.assertEqual(self.line(3), many(MARK))


class ScrubStartTests(EraseCase):
    """``muninn scrub`` finds the start of its text in a cut prompt."""

    def scrubbed(
        self, text: str, *records: Record
    ) -> tuple[object, list[str]]:
        """Scrub a text in one chat, and return the count and the prompts."""
        self.write(rollout(A), [head(), *records])
        self.run_ingest()
        dry = scrub.scrub(
            self.conn, home=self.home, text=text, yes=False, env=self.env
        )
        out = scrub.scrub(
            self.conn, home=self.home, text=text, yes=True, env=self.env
        )
        self.assertEqual(
            (dry["raw_lines"], out["residue"]), (out["raw_lines"], 0)
        )
        found = [
            json.loads(body)["lastPrompt"]
            for _, body in store_text.raw_lines(self.conn)
            if b'"lastPrompt"' in body
        ]
        return out["raw_lines"], found

    def test_a_cut_start_goes_with_one_command(self) -> None:
        """The count has the line of the message and the cut prompt."""
        cut = last(CUT + "\u2026")
        count, found = self.scrubbed(LONG, user_msg(1, LONG), cut)
        self.assertEqual((count, found), (2, [MARK]))

    def test_a_cut_start_with_no_message_goes_too(self) -> None:
        """An earlier erase can have removed the message."""
        count, found = self.scrubbed(LONG, last(CUT + "\u2026"))
        self.assertEqual((count, found), (1, [MARK]))

    def test_a_cut_start_from_after_an_erase_goes(self) -> None:
        """An open chat can write the line again."""
        path = self.write(rollout(A), [head(), user_msg(1, LONG)])
        self.run_ingest()
        self.erase(event_ref=REF)
        self.append(path, [last(CUT + "\u2026")])
        self.run_ingest()
        out = scrub.scrub(
            self.conn, home=self.home, text=LONG, yes=True, env=self.env
        )
        self.assertEqual((out["raw_lines"], out["residue"]), (1, 0))
        bodies = b"".join(b for _, b in store_text.raw_lines(self.conn))
        self.assertNotIn(b"quoted", bodies)

    def test_a_cut_prompt_can_keep_double_spaces(self) -> None:
        """Claude Code changes only the line ends."""
        text = "first  words\nand  more " * 9
        prompt = f"see  this: {text}"
        cut = prompt.replace("\n", " ")[:150] + "\u2026"
        count, found = self.scrubbed(text, user_msg(1, prompt), last(cut))
        self.assertEqual((count, found), (2, [f"see  this: {MARK}"]))

    def test_the_cut_can_be_in_the_text(self) -> None:
        """The words before the text stay, also for a short start."""
        prompt = f"the key is hunter2 {LONG}"
        text = f"hunter2 {LONG}".strip()
        cut = " ".join(prompt.split())[:15]
        _, found = self.scrubbed(text, user_msg(1, prompt), last(cut))
        self.assertEqual(found, [f"the key is {MARK}"])

    def test_the_same_start_of_a_different_message_stays(self) -> None:
        """That message keeps these words, and the line can be its copy."""
        other = user_msg(3, CUT + " and a different end")
        count, found = self.scrubbed(LONG, user_msg(1, LONG), last(CUT), other)
        self.assertEqual((count, found), (1, [CUT]))


class OffsetTests(unittest.TestCase):
    """Offsets of a scrubbed text in the text of the provider."""

    def test_each_offset_after_two_spans_maps_back(self) -> None:
        """The marker is shorter than the first span."""
        text = "a" * 100 + "b" * 100 + "c" * 100 + "x" * 20
        spans = [(0, 100), (200, 300)]
        short = scrub_spans.apply_text(text, spans)
        for at in range(short.index("x"), len(short)):
            start = scrub_spans.to_original(at, spans)
            self.assertEqual(start, 300 + at - short.index("x"))


class MoveTests(CliCase):
    """A rebuild, an export and an erase in a bundle."""

    def setUp(self) -> None:
        super().setUp()
        self.write(
            rollout(A),
            [
                codex_meta("user", A, cwd=str(self.repo)),
                user_msg(1, LONG),
                last(CUT),
                reply(3, "ok"),
            ],
        )
        self.run_command("ingest")

    def run_command(self, *argv: str) -> dict[str, object]:
        """Run one command and check its exit code."""
        code, out, _ = self.muninn(*argv)
        self.assertEqual(code, 0, out)
        return out

    def prompts(self, db: Path) -> tuple[list[str], int]:
        """Return the cut prompts and the number of scrub records."""
        with closing(store.connect_ro(db)) as conn:
            found = [
                json.loads(body)["lastPrompt"]
                for _, body in store_text.raw_lines(conn)
                if b'"lastPrompt"' in body
            ]
            count = conn.execute("SELECT count(*) FROM scrub_record")
            return found, count.fetchone()[0]

    def test_a_rebuild_and_an_export_keep_the_change(self) -> None:
        """The record moves with the store."""
        self.run_command("erase", "--event", REF, "--yes")
        live = store.db_path(self.home)
        self.assertEqual(self.prompts(live), ([MARK], 1))
        self.run_command("rebuild")
        self.assertEqual(self.prompts(live), ([MARK], 1))
        self.run_command("export", "--to", str(self.tmp / "b"))
        moved = self.tmp / "b" / "muninn.sqlite"
        self.assertEqual(self.prompts(moved), ([MARK], 1))
        self.home = self.tmp / "other"
        self.env["MUNINN_HOME"] = str(self.home)
        self.run_command("import", str(self.tmp / "b"))
        self.assertEqual(self.prompts(store.db_path(self.home)), ([MARK], 1))
        self.run_command("ingest", "--full")
        self.assertEqual(self.prompts(store.db_path(self.home)), ([MARK], 1))

    def test_a_bundle_erase_changes_the_line_with_no_record(self) -> None:
        """A record would tell the receiver what is gone."""
        bundle = self.tmp / "b"
        self.run_command("export", "--to", str(bundle))
        argv = ("erase", "--bundle", str(bundle), "--event", REF)
        dry = self.run_command(*argv, "--dry-run")
        out = self.run_command(*argv, "--yes")
        for answer in (dry, out):
            self.assertEqual(answer["scrubbed_lines"], 1)
        self.assertEqual((out["residue"], out["removed"]), (0, dry["removed"]))
        self.assertEqual(self.prompts(bundle / "muninn.sqlite"), ([MARK], 0))


if __name__ == "__main__":
    unittest.main()
