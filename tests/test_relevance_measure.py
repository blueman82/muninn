"""The relevance measure: fixture mode, home mode and privacy."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from functools import cache
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "relevance"
ROOT_NAMES = ("claude-projects", "codex-sessions")
CANARY = "canarytext"
BASE_COMMIT = "29c175bd"
PROVIDERS = ("claude", "codex")
# A record with a date in the middle of the fixture sessions.
FREEZE = {"commit": "abc1234", "date": "2026-11-13", "salt": "synthetic"}
RANKED = (
    "cases",
    "found_at_1",
    "found_at_3",
    "found_at_10",
    "mrr",
    "sample",
    "population",
    "other_population",
    "template_population",
)
REPLAY = ("cases", "found_at_1", "found_at_3", "mrr", "noise_at_3")
BOUNDED = ("risk", "risk_upper", "coverage", "coverage_lower")
RECALL = (
    "cases",
    "unreachable",
    "unlabelled",
    "top1_relevant",
    "top1_noise",
    "silent",
    "no_data",
    "echo",
    *BOUNDED,
    "sample",
    "population",
    "labelled_population",
)
GROUPS = ("other", "template")
UNRATED = (
    "items",
    "unresolved",
    "before_request",
    "missing",
    "no_data",
    "silent_sessions",
)
FIELDS: dict[str, tuple[str, ...]] = {
    "start_ratings": (
        "sessions",
        "other_sessions",
        "template_sessions",
        "useful",
        "noise",
        "uncertain",
        "unassessed",
        "precision",
    ),
    "know_search_replay": REPLAY,
    "know_context_replay": REPLAY,
    "known_text_search_prompt": RANKED,
    "known_text_search_reply": RANKED,
    "opened_after_search": RANKED,
    "auto_recall_full": GROUPS,
    "auto_recall_rare": GROUPS,
    "rating_labels": ("full", "rare"),
    "unrated": UNRATED,
}
KNOWLEDGE_IN = (
    "cases",
    "ok",
    "evidence_not_live",
    "line_missing",
    "line_changed",
    "excerpt_missing",
    "claim_unsupported",
    "failures",
)
FAULTS = KNOWLEDGE_IN[2:7]
RATIOS = {"precision", "mrr", *BOUNDED}
META = {
    "mode",
    "split",
    "events",
    "knowledge",
    "limit",
    "used_unnamed",
    "freeze",
    "owner",
    "excluded",
    "start_sessions_limit",
    "start_sessions_cut",
    "codex_owner_source",
    "default_limit",
    "default_limit_reduced",
}


def recall_parts(
    sections: dict[str, Any],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Return each recall part of one provider.

    Args:
        sections: The sections of a provider.

    Returns:
        The part of each method and group.
    """
    rated = sections["rating_labels"]
    methods = {
        "auto_recall_full": sections["auto_recall_full"],
        "auto_recall_rare": sections["auto_recall_rare"],
        "rating_full": rated["full"],
        "rating_rare": rated["rare"],
    }
    return {
        (name, group): groups[group]
        for name, groups in methods.items()
        for group in GROUPS
    }


def base_env(raw: Path) -> dict[str, str]:
    """Return a caller environment in a synthetic setting.

    Args:
        raw: The folder of the setting. It gets ``home``, ``data``
            and ``tmp``.

    Returns:
        The environment for a run of the measure.
    """
    for name in ("home", "data", "tmp"):
        (raw / name).mkdir(exist_ok=True)
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("MUNINN_HOME", "MUNINN_ROOTS", "TMPDIR")
    }
    return env | {
        "HOME": str(raw / "home"),
        "TMPDIR": str(raw / "tmp"),
        "MUNINN_HOME": str(raw / "data"),
        "MUNINN_ROOTS": json.dumps({"claude-projects": str(raw / "x")}),
    }


def run_measure(raw: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    """Run the measure as a person runs it.

    Args:
        raw: The folder of the synthetic setting.
        *extra: More command arguments.

    Returns:
        The finished process with its text output.
    """
    return subprocess.run(
        [sys.executable, "-m", "tools.relevance", *extra],
        cwd=ROOT,
        env=base_env(raw),
        capture_output=True,
        text=True,
        timeout=1200,
        check=False,
    )


def digests(folder: Path) -> dict[str, str]:
    """Return the SHA-256 of each file under a folder.

    Args:
        folder: The folder to read.

    Returns:
        The digest of each file by its relative path.
    """
    return {
        str(path.relative_to(folder)): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def make_home(raw: Path) -> tuple[Path, str]:
    """Ingest a copy of the fixture transcripts into a new data folder.

    Args:
        raw: The folder of the synthetic setting.

    Returns:
        The data folder and the JSON map of the transcript roots.
    """
    roots: dict[str, str] = {}
    for name in ROOT_NAMES:
        target = raw / "roots" / name
        shutil.copytree(FIXTURE / name, target)
        roots[name] = str(target)
    home = raw / "store"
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


@cache
def fixture_runs() -> dict[str, Any]:
    """Run the measure on the fixture and keep what the tests check.

    Returns:
        The processes and the state of the folders after the runs.
    """
    with tempfile.TemporaryDirectory() as text:
        raw = Path(text)
        (raw / "data").mkdir()
        (raw / "data" / "marker").write_text("keep")
        record = raw / "freeze.json"
        record.write_text(json.dumps(FREEZE))
        freeze = ("--freeze", str(record))
        before = digests(raw / "data")
        first = run_measure(raw)
        tmp_first = sorted(p.name for p in (raw / "tmp").iterdir())
        second = run_measure(raw)
        return {
            "first": first,
            "second": second,
            "dev": run_measure(raw, "--split", "dev", *freeze),
            "holdout": run_measure(raw, "--split", "holdout", *freeze),
            "small": run_measure(raw, "--limit", "2"),
            "one": run_measure(raw, "--limit", "1"),
            "local": (raw / "home" / ".local").exists(),
            "before": before,
            "after": digests(raw / "data"),
            "tmp_first": tmp_first,
            "tmp_last": sorted(p.name for p in (raw / "tmp").iterdir()),
        }


@cache
def base_run() -> subprocess.CompletedProcess[str]:
    """Run the measure on the fixture with the package of the base commit.

    Returns:
        The finished process of the run with ``--source``.
    """
    archive = subprocess.run(
        ["git", "archive", "--format=tar", BASE_COMMIT, "muninn"],
        cwd=ROOT,
        capture_output=True,
        timeout=120,
        check=True,
    )
    with tempfile.TemporaryDirectory() as text:
        raw = Path(text)
        base = raw / "base"
        base.mkdir()
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(base, filter="data")
        return run_measure(raw, "--source", str(base))


def parsed(done: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    """Return the JSON object of a run.

    Args:
        done: A finished run of the measure.

    Returns:
        The object that the run printed.
    """
    return json.loads(done.stdout)


class FixtureModeTests(unittest.TestCase):
    """The measure on the synthetic fixture."""

    def assert_ran(self, done: subprocess.CompletedProcess[str]) -> None:
        """Assert that one run of the measure ended well.

        Args:
            done: The finished process.
        """
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip().count("\n"), 0)
        self.assertIsInstance(json.loads(done.stdout), dict)

    def assert_values(
        self, part: dict[str, Any], fields: tuple[str, ...]
    ) -> None:
        """Assert the fields of one flat section and their values.

        Args:
            part: The section.
            fields: The field names.
        """
        self.assertEqual(set(part), set(fields))
        for field in fields:
            value = part[field]
            if value is None:
                self.assertIn(field, BOUNDED)
                continue
            self.assertIsInstance(value, int | float)
            self.assertGreaterEqual(value, 0)
            if field in RATIOS:
                self.assertLessEqual(value, 1)
                self.assertEqual(value, round(value, 3))

    def test_two_runs_print_the_same_bytes(self) -> None:
        runs = fixture_runs()
        self.assert_ran(runs["first"])
        self.assert_ran(runs["second"])
        self.assertEqual(runs["first"].stdout, runs["second"].stdout)

    def test_output_has_each_key_and_field(self) -> None:
        out = parsed(fixture_runs()["first"])
        self.assertEqual(set(out), {"meta", "knowledge_in", "claude", "codex"})
        self.assertEqual(set(out["meta"]), META)
        self.assertEqual(out["meta"]["mode"], "fixture")
        self.assertEqual(out["meta"]["split"], "all")
        self.assertEqual(out["meta"]["used_unnamed"], "removed")
        self.assertEqual(out["meta"]["codex_owner_source"], "cli")
        self.assertIsNone(out["meta"]["freeze"])
        self.assertEqual(set(out["knowledge_in"]), set(KNOWLEDGE_IN))
        for provider in PROVIDERS:
            sections = out[provider]
            self.assertEqual(set(sections), set(FIELDS))
            for section, fields in FIELDS.items():
                with self.subTest(provider=provider, section=section):
                    if fields in (GROUPS, ("full", "rare")):
                        self.assertEqual(set(sections[section]), set(fields))
                    else:
                        self.assert_values(sections[section], fields)
            for key, part in recall_parts(sections).items():
                with self.subTest(provider=provider, part=key):
                    self.assert_values(part, RECALL)

    def test_meta_holds_no_path(self) -> None:
        out = parsed(fixture_runs()["first"])
        for value in out["meta"].values():
            self.assertNotIn("/", str(value))

    def test_each_fixture_note_gets_its_status(self) -> None:
        cases = json.loads((FIXTURE / "cases.json").read_text())
        notes = cases["notes"]
        part = parsed(fixture_runs()["first"])["knowledge_in"]
        faults = [note.get("fault") for note in notes]
        self.assertGreaterEqual(faults.count(None), 3)
        self.assertEqual(part["cases"], len(notes))
        self.assertEqual(part["ok"], faults.count(None))
        for status in FAULTS:
            with self.subTest(status=status):
                self.assertGreaterEqual(faults.count(status), 1)
                self.assertEqual(part[status], faults.count(status))
        bad = len(notes) - faults.count(None)
        self.assertEqual(len(part["failures"]), bad)
        self.assertEqual(part["failures"], sorted(part["failures"]))
        self.assertEqual(len(set(part["failures"])), bad)

    def test_fault_values_are_failure_statuses(self) -> None:
        cases = json.loads((FIXTURE / "cases.json").read_text())
        for note in cases["notes"]:
            if "fault" in note:
                self.assertIn(note["fault"], FAULTS)

    def test_fixture_transcripts_hold_the_canary(self) -> None:
        for name in ROOT_NAMES:
            files = sorted((FIXTURE / name).rglob("*.jsonl"))
            with self.subTest(root=name):
                self.assertGreater(len(files), 0)
                for path in files:
                    self.assertIn(CANARY, path.read_text())

    def test_output_holds_no_transcript_text(self) -> None:
        runs = fixture_runs()
        for name in ("first", "dev", "holdout", "small", "one"):
            done: subprocess.CompletedProcess[str] = runs[name]
            with self.subTest(run=name):
                self.assert_ran(done)
                self.assertNotIn(CANARY, done.stdout + done.stderr)

    def test_caller_data_and_home_stay_untouched(self) -> None:
        runs = fixture_runs()
        self.assert_ran(runs["first"])
        self.assertFalse(runs["local"])
        self.assertEqual(runs["before"], runs["after"])

    def test_temp_folder_is_removed_after_each_run(self) -> None:
        runs = fixture_runs()
        self.assert_ran(runs["first"])
        self.assertEqual(runs["tmp_first"], [])
        self.assertEqual(runs["tmp_last"], [])

    def test_missing_fixture_exits_two_with_no_stdout(self) -> None:
        with tempfile.TemporaryDirectory() as text:
            raw = Path(text)
            done = run_measure(raw, "--fixture", str(raw / "absent"))
        self.assertEqual(done.returncode, 2)
        self.assertEqual(done.stdout, "")
        self.assertNotEqual(done.stderr.strip(), "")

    def test_base_package_runs_with_the_same_keys(self) -> None:
        done = base_run()
        self.assert_ran(done)
        base = parsed(done)
        out = parsed(fixture_runs()["first"])
        self.assertEqual(set(base), set(out))
        for provider in PROVIDERS:
            self.assertEqual(set(base[provider]), set(FIELDS))


if __name__ == "__main__":
    unittest.main()
