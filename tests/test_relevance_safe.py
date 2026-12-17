"""A home run leaves the data folder as it was and keeps no temp copy."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.relevance_support import make_scenario
from tests.store_merge_support import OLD_WORD, schema4_store
from tests.store_support import SPILLING_WRITER, Child
from tests.test_relevance_measure import ROOT, base_env, digests

# Report each file and each database of the data folder that the run opens.
WATCHED = """
import sys
sys.path.insert(0, sys.argv[1])
def hook(event, args):
    if event in ("open", "sqlite3.connect") and "scn-store" in str(args[0]):
        sys.__stderr__.write(f"SEEN {event} {args[0]}\\n")
sys.addaudithook(hook)
from tools import relevance
sys.exit(relevance.main(sys.argv[2:]))
"""
# The first ``muninn`` command of the run raises an error.
BROKEN = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from muninn import cli
def broken(argv=None):
    copy = Path(os.environ["MUNINN_HOME"]) / "muninn.sqlite"
    sys.__stderr__.write(f"copy {copy.is_file()}\\n")
    raise RuntimeError("synthetic")
cli.main = broken
from tools import relevance
sys.exit(relevance.main(sys.argv[2:]))
"""
# The first ``muninn`` command of the run waits for a signal. A second
# thread gets each signal, so the signal does not end a sleep of the main
# thread. Python then runs the handler only after that sleep. One long sleep
# would hide the signal for its full length. So the wait has short steps.
HOLD = """
def hold(argv=None):
    import signal, sys, threading, time
    threading.Thread(target=time.sleep, args=(90,), daemon=True).start()
    stops = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    signal.pthread_sigmask(signal.SIG_BLOCK, stops)
    sys.__stdout__.write("ready\\n")
    sys.__stdout__.flush()
    end = time.monotonic() + 60
    while time.monotonic() < end:
        time.sleep(0.05)
    raise SystemExit(3)
"""
STOPPED = f"""
import sys
sys.path.insert(0, sys.argv[1])
from muninn import cli
{HOLD}
cli.main = hold
from tools import relevance
sys.exit(relevance.main(sys.argv[2:]))
"""
# The same run, which starts with each stop signal ignored.
IGNORED = f"""
import signal
for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
    signal.signal(number, signal.SIG_IGN)
{STOPPED}
"""

# A signal arrives while the first ``muninn`` command reads its arguments.
# That command catches ``SystemExit`` there, so the stop must come again.
PARSING = """
import signal, sys
sys.path.insert(0, sys.argv[1])
from muninn import cli
build = cli.build_parser
sent = []
def watched():
    parser = build()
    read = parser.parse_args
    def parse_args(args=None, namespace=None):
        if sent:
            sys.__stderr__.write("later command\\n")
        else:
            sent.append(True)
            sys.__stderr__.write("sent\\n")
            signal.raise_signal(int(sys.argv[2]))
        return read(args, namespace)
    parser.parse_args = parse_args
    return parser
cli.build_parser = watched
from tools import relevance
sys.exit(relevance.main(sys.argv[3:]))
"""


def stamps(folder: Path) -> dict[str, tuple[int, int, str]]:
    """Return the size, the time and the SHA-256 of each file.

    Args:
        folder: The folder to read.

    Returns:
        The three values of each file by its relative path.
    """
    return {
        name: (
            (folder / name).stat().st_size,
            (folder / name).stat().st_mtime_ns,
            digest,
        )
        for name, digest in digests(folder).items()
    }


def run_script(
    raw: Path, script: str, *args: str
) -> subprocess.CompletedProcess[str]:
    """Run the measure through a script that watches or breaks it.

    Args:
        raw: The folder of the synthetic setting.
        script: The Python code.
        *args: The arguments of the measure.

    Returns:
        The finished process.
    """
    return subprocess.run(
        [sys.executable, "-B", "-c", script, str(ROOT), *args],
        cwd=ROOT,
        env=base_env(raw),
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )


class DataFolderTests(unittest.TestCase):
    """A home run reads the data folder and changes nothing in it."""

    def current_store(self, raw: Path) -> tuple[Path, str]:
        """Make a store of the current schema.

        Args:
            raw: The folder of the synthetic setting.

        Returns:
            The data folder and the JSON map of the transcript roots.
        """
        return make_scenario(raw)

    def old_store(self, raw: Path) -> tuple[Path, str]:
        """Make a store of an earlier schema.

        Args:
            raw: The folder of the synthetic setting.

        Returns:
            The data folder and an empty map of transcript roots.
        """
        home = raw / "scn-store"
        home.mkdir(mode=0o700)
        schema4_store(home / "muninn.sqlite", OLD_WORD)
        return home, "{}"

    def hot_store(self, raw: Path) -> tuple[Path, str]:
        """Make a store whose writer died in a transaction.

        Args:
            raw: The folder of the synthetic setting.

        Returns:
            The data folder and the JSON map of the transcript roots.
        """
        home, roots = make_scenario(raw)
        child = Child(self, SPILLING_WRITER, home / "muninn.sqlite")
        child.wait_ready()
        child.kill()
        self.assertTrue((home / "muninn.sqlite-journal").exists())
        return home, roots

    def test_home_run_leaves_the_data_folder_as_it_was(self) -> None:
        cases = (
            ("current", self.current_store, 0),
            ("earlier schema", self.old_store, 0),
            ("hot journal", self.hot_store, 2),
        )
        for name, make, code in cases:
            with (
                self.subTest(store=name),
                tempfile.TemporaryDirectory() as text,
            ):
                raw = Path(text)
                home, roots = make(raw)
                before = stamps(home)
                args = ("--home", str(home), "--roots", roots)
                done = run_script(raw, WATCHED, *args)
                self.assertEqual(done.returncode, code, done.stderr)
                self.assertEqual(stamps(home), before)
                self.assertEqual(list((raw / "tmp").iterdir()), [])
                self.assert_only_reads(done.stderr)
                if code:
                    self.assert_refused(done)

    def assert_only_reads(self, report: str) -> None:
        """Assert one read-only database open and only call-log reads.

        Args:
            report: The error output of the watched run.
        """
        seen = [
            line.split(" ", 2)[1:]
            for line in report.splitlines()
            if line.startswith("SEEN ")
        ]
        stores = [name for event, name in seen if event != "open"]
        files = {Path(name).name for event, name in seen if event == "open"}
        self.assertEqual(len(stores), 1, stores)
        self.assertIn("mode=ro", stores[0])
        self.assertLessEqual(files, {"calls.jsonl", "calls.jsonl.1"})

    def assert_refused(self, done: subprocess.CompletedProcess[str]) -> None:
        """Assert a refusal with a message and no output.

        Args:
            done: The finished process.
        """
        self.assertEqual(done.stdout, "")
        lines = done.stderr.splitlines()
        self.assertTrue([x for x in lines if not x.startswith("SEEN ")])


class TempCopyTests(unittest.TestCase):
    """The tool removes its temp copy when the run stops early."""

    def test_error_leaves_no_temp_copy(self) -> None:
        # A guard: it passes before the change and must still pass.
        with tempfile.TemporaryDirectory() as text:
            raw = Path(text)
            home, roots = make_scenario(raw)
            args = ("--home", str(home), "--roots", roots)
            done = run_script(raw, BROKEN, *args)
            self.assertNotEqual(done.returncode, 0)
            self.assertIn("copy True", done.stderr)
            self.assertEqual(list((raw / "tmp").iterdir()), [])

    @unittest.skipIf(os.name == "nt", "needs POSIX signals")
    def test_signal_in_the_argument_read_ends_the_run(self) -> None:
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with (
                self.subTest(signal=number),
                tempfile.TemporaryDirectory() as text,
            ):
                raw = Path(text)
                home, roots = make_scenario(raw)
                args = ("--home", str(home), "--roots", roots)
                done = run_script(raw, PARSING, str(int(number)), *args)
                self.assertIn("sent", done.stderr)
                self.assertEqual(done.returncode, 128 + number, done.stderr)
                self.assertEqual(done.stdout, "")
                self.assertNotIn("later command", done.stderr)
                self.assertEqual(list((raw / "tmp").iterdir()), [])

    @unittest.skipIf(os.name == "nt", "needs POSIX signals")
    def test_signal_leaves_no_temp_copy(self) -> None:
        with tempfile.TemporaryDirectory() as text:
            raw = Path(text)
            home, roots = make_scenario(raw)
            tree = raw / "tree"
            shutil.copytree(
                ROOT / "muninn",
                tree / "muninn",
                ignore=shutil.ignore_patterns("__pycache__"),
            )
            with (tree / "muninn" / "cli.py").open("a") as code:
                code.write(f"\n{HOLD}\nmain = hold\n")
            args = ["--home", str(home), "--roots", roots]
            script = [sys.executable, "-B", "-c"]
            direct = [*script, STOPPED, str(ROOT), *args]
            ignored = [*script, IGNORED, str(ROOT), *args]
            module = [sys.executable, "-B", "-m", "tools.relevance"]
            source = [*module, "--source", str(tree), *args]
            numbers = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
            runs = (
                ("direct", direct),
                ("ignored", ignored),
                ("source", source),
            )
            for name, argv in runs:
                for number in numbers:
                    with self.subTest(run=name, signal=number):
                        self.assert_stops_clean(raw, argv, number)

    def assert_stops_clean(
        self, raw: Path, argv: list[str], number: int
    ) -> None:
        """Send a signal to a run that holds its temp copy.

        Args:
            raw: The folder of the synthetic setting.
            argv: The command of the run.
            number: The signal.
        """
        proc = subprocess.Popen(
            argv,
            cwd=ROOT,
            env=base_env(raw),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        assert proc.stdout is not None
        try:
            self.assertEqual(proc.stdout.readline().strip(), "ready")
            self.assertNotEqual(list((raw / "tmp").iterdir()), [])
            proc.send_signal(number)
            self.assertEqual(proc.wait(timeout=50), 128 + number)
            self.assertEqual(list((raw / "tmp").iterdir()), [])
        finally:
            proc.kill()
            proc.wait()
            proc.stdout.close()
            shutil.rmtree(raw / "tmp", ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
