"""Tombstones, scrubs and erase keep to the origin of the data.

Synthetic Codex rollouts, temp homes and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import unittest
from contextlib import closing
from unittest import mock

from muninn import store, store_check, store_move, store_text
from muninn.store_mark import CLEAN_FILE
from tests.ingest_support import Record, rollout
from tests.store_merge_support import (
    MINE_WORD,
    MergeCase,
    journal,
    merge_tables,
)
from tests.store_move_support import (
    GONE,
    GONE_WORD,
    KEEP,
    REF,
    SCRUB_WORD,
    TOOL_WORD,
    WORD,
)


class MergeEraseTests(MergeCase):
    """A tombstone of one origin acts only on that origin."""

    def test_a_bundle_tombstone_removes_its_own_events(self) -> None:
        self.merged()
        self.assertTrue(self.hits(WORD, "--all-projects"))
        self.computer_a()
        self.ok("erase", "--match", WORD, "--yes")
        newer = self.tmp / "newer"
        self.ok("export", "--to", str(newer))
        self.colleague_again()
        out = self.merge(bundle=newer)
        self.assertGreater(out["removed"]["events"], 0)
        self.assertEqual(self.hits(WORD, "--all-projects"), [])
        self.assertTrue(self.hits(MINE_WORD))

    def test_each_change_from_a_bundle_forgets_the_clean_record(self) -> None:
        """Its store file or its erasures can leave text in empty space."""
        self.merged()
        mark = self.home / CLEAN_FILE
        for argv in (
            ("import", str(self.bundle), "--merge"),
            ("erase", "--origin", self.origin(), "--yes"),
        ):
            with self.subTest(argv[0]):
                mark.touch(0o600)
                self.ok(*argv)
                self.assertFalse(mark.exists())
        empty = self.tmp / "empty"
        empty.mkdir(mode=0o700)
        (empty / CLEAN_FILE).touch(0o600)
        store_move.import_bundle(empty, self.bundle, 0)
        self.assertFalse((empty / CLEAN_FILE).exists())

    def test_a_merge_waits_for_a_store_check(self) -> None:
        self.merged()
        with (
            closing(store.connect_ro(store.db_path(self.home))) as live,
            store_check.private_copy(live, self.home),
            mock.patch.object(store_check, "_STOP_WAIT_S", 0),
        ):
            code, out, _ = self.muninn("import", str(self.bundle), "--merge")
        self.assertEqual((code, out["error"]), (3, "busy"))
        self.merge()

    def test_a_tombstone_keeps_to_its_origin(self) -> None:
        self.export()
        self.colleague()
        self.write(rollout(GONE), self.gone_records())
        self.ok("ingest")
        self.assertTrue(self.hits(GONE_WORD))
        self.merge()
        for argv in ((), ("--full",)):
            self.ok("ingest", *argv)
            self.assertEqual(self.origins_of(GONE_WORD), {"local"}, argv)

    def test_a_local_erase_keeps_imported_data_away(self) -> None:
        self.merged()
        self.ok("erase", "--match", WORD, "--yes")
        self.assertEqual(self.hits(WORD, "--all-projects"), [])
        out = self.merge()
        self.assertEqual(out["added"]["events"], 0)
        self.assertEqual(self.hits(WORD, "--all-projects"), [])
        self.computer_a()
        newer = self.tmp / "newer"
        self.ok("export", "--to", str(newer))
        self.colleague_again()
        self.merge(bundle=newer)
        self.assertEqual(self.hits(WORD, "--all-projects"), [])
        self.assertTrue(self.hits(MINE_WORD))

    def test_an_erase_by_ref_reaches_one_origin(self) -> None:
        self.merged()
        ref = f"{REF}@{self.origin()}"
        self.ok("open", ref)
        self.ok("erase", "--event", ref, "--yes")
        code, _, _ = self.muninn("open", ref)
        self.assertNotEqual(code, 0)
        self.assertTrue(self.hits(MINE_WORD))

    def test_scrubbed_text_stays_scrubbed(self) -> None:
        self.merged()
        prompt = f"codex:{KEEP}:2.1@{self.origin()}"
        raw = self.ok("open", prompt, "--raw")
        self.assertNotIn(SCRUB_WORD, str(raw))
        self.assertEqual(self.hits(SCRUB_WORD, "--all-projects"), [])
        found = self.ok("search", TOOL_WORD, "--all-projects")
        self.assertTrue(found["tool_output_hits"])
        ref = found["tool_output_hits"][0]["ref"]
        self.ok("scrub", TOOL_WORD, "--yes")
        self.merge()
        found = self.ok("search", TOOL_WORD, "--all-projects")
        self.assertEqual(found["tool_output_hits"], [])
        self.assertEqual(found["hits"], [])
        self.assertNotIn(TOOL_WORD, str(self.ok("open", ref, "--raw")))

    def test_erase_by_origin_removes_one_origin(self) -> None:
        self.export()
        self.colleague()
        before = merge_tables(self.home)
        kept = journal(self.home)
        origin = self.merge()["origin"]
        self.ok("erase", "--origin", origin)
        self.assertTrue(self.hits(WORD, "--all-projects"))
        self.ok("erase", "--origin", origin, "--yes")
        self.assertEqual(self.hits(WORD, "--all-projects"), [])
        found = self.ok("search", TOOL_WORD, "--all-projects")
        self.assertEqual(found["tool_output_hits"], [])
        self.assertEqual(merge_tables(self.home), before)
        self.assertEqual(journal(self.home), kept)
        listed = self.ok("origins")["origins"]
        self.assertEqual([item["origin"] for item in listed], ["local"])
        self.assertTrue(self.hits(MINE_WORD))

    def test_erase_by_origin_refuses_local_and_unknown(self) -> None:
        self.merged()
        cases = (
            ("local", "origin_local"),
            ("0123456789ab", "origin_unknown"),
        )
        for name, error in cases:
            code, out, _ = self.muninn("erase", "--origin", name, "--yes")
            self.assertEqual((code, out["error"]), (2, error))
        self.assertTrue(self.hits(MINE_WORD))
        self.assertTrue(self.hits(WORD, "--all-projects"))

    def test_imported_data_survives_ingest_and_rebuild(self) -> None:
        self.merged()
        origin = self.origin()
        for argv in (("ingest",), ("ingest", "--full"), ("rebuild",)):
            self.ok(*argv)
            self.assertEqual(self.origins_of(WORD), {origin}, argv)
            listed = self.ok("origins")["origins"]
            found = {item["origin"] for item in listed}
            self.assertEqual(found, {"local", origin}, argv)


class MergeChangedLineTests(MergeCase):
    """A raw line with no event repeats a reply of computer A."""

    def keep_records(self) -> list[Record]:
        """Add a line with the reply and other text."""
        words = [{"text": f"the notes name {WORD}"}, {"text": "the end"}]
        extra: Record = {"type": "compacted", "payload": {"history": words}}
        return [*super().keep_records(), extra]

    def bodies(self) -> bytes:
        """Return all archived raw lines of the current computer."""
        with closing(store.connect_ro(store.db_path(self.home))) as conn:
            return b"".join(b for _, b in store_text.raw_lines(conn))

    def test_a_second_merge_brings_the_change(self) -> None:
        self.merged()
        self.assertIn(WORD.encode(), self.bodies())
        self.computer_a()
        self.ok("erase", "--event", REF, "--yes")
        newer = self.tmp / "newer"
        self.ok("export", "--to", str(newer))
        self.colleague_again()
        self.merge(bundle=newer)
        self.assertNotIn(WORD.encode(), self.bodies())
        self.assertIn(b"the end", self.bodies())

    def test_a_scrub_of_a_changed_line_goes_to_a_held_line(self) -> None:
        """An erase and an ingest changed the lines before a first merge."""
        self.ok("erase", "--event", REF, "--yes")
        words = [{"text": f"the notes name {WORD}"}, {"text": "one more"}]
        path = next(self.roots["codex-sessions"].rglob(f"*{KEEP}*"))
        later = {"type": "compacted", "payload": {"history": words}}
        self.append(path, [later])
        self.ok("ingest")
        self.export()
        self.colleague()
        self.merge()
        for word in (b"the end", b"one more"):
            self.assertIn(word, self.bodies())
        self.computer_a()
        self.ok("scrub", "the end", "--yes")
        self.ok("scrub", "one more", "--yes")
        newer = self.tmp / "newer"
        self.ok("export", "--to", str(newer))
        self.colleague_again()
        self.merge(bundle=newer)
        for word in (b"the end", b"one more", WORD.encode()):
            self.assertNotIn(word, self.bodies())


if __name__ == "__main__":
    unittest.main()
