"""The memory disk of the test runner starts, ends and can be missing."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools import memory_disk, run_tests

DEVICE = "/dev/disk99"


class FakeCommands:
    """Record the disk commands, and refuse the ones that a test names."""

    def __init__(self, refuse: str = "") -> None:
        """Keep the word that makes a command fail.

        Args:
            refuse: A word of the command to refuse, or an empty text.
        """
        self.refuse = refuse
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *argv: str) -> str:
        """Record one command and give the device for an attach."""
        self.calls.append(argv)
        if self.refuse and self.refuse in argv:
            raise subprocess.CalledProcessError(1, argv)
        return f"{DEVICE}   \n" if "attach" in argv else ""

    def detached(self) -> list[str]:
        """Return the targets of the detach commands."""
        return [call[2] for call in self.calls if call[1] == "detach"]


class MemoryDiskCase(unittest.TestCase):
    """Replace the disk commands and the temporary folder."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.use(FakeCommands())
        patch = mock.patch.object(tempfile, "tempdir", temp.name)
        patch.start()
        self.addCleanup(patch.stop)

    def use(self, fake: FakeCommands) -> None:
        """Send the disk commands to a fake.

        Args:
            fake: The fake that records the commands.
        """
        self.fake = fake
        patch = mock.patch.object(memory_disk, "_run", fake)
        patch.start()
        self.addCleanup(patch.stop)


class FolderTest(MemoryDiskCase):
    """The folder exists for one run only."""

    def test_disk_goes_after_the_run(self) -> None:
        with memory_disk.memory_folder() as folder:
            self.assertEqual(folder, self.temp / f"muninn-tests-{os.getpid()}")
            self.assertEqual(self.fake.detached(), [])
            self.assertEqual(list(self.temp.iterdir()), [folder])
        self.assertEqual(self.fake.detached(), [DEVICE])
        self.assertEqual(list(self.temp.iterdir()), [])

    def test_disk_is_in_a_private_folder_of_the_user(self) -> None:
        with memory_disk.memory_folder() as folder:
            assert folder is not None
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
            mounts = [call for call in self.fake.calls if "mount" in call]
            self.assertEqual(len(mounts), 1)
            self.assertIn(str(folder), mounts[0])

    def test_disk_goes_after_an_interrupt(self) -> None:
        with (
            self.assertRaises(KeyboardInterrupt),
            memory_disk.memory_folder(),
        ):
            raise KeyboardInterrupt
        self.assertEqual(self.fake.detached(), [DEVICE])

    def test_refused_disk_gives_no_folder(self) -> None:
        for word, gone in (
            ("attach", []),
            ("erasevolume", [DEVICE]),
            ("-mountPoint", [DEVICE]),
        ):
            with self.subTest(word=word):
                self.use(FakeCommands(word))
                with memory_disk.memory_folder() as folder:
                    self.assertIsNone(folder)
                self.assertEqual(self.fake.detached(), gone)

    def test_only_the_disk_of_an_ended_run_goes_at_the_start(self) -> None:
        with subprocess.Popen(["/usr/bin/true"]) as ended:
            pass
        old = self.temp / f"muninn-tests-{ended.pid}"
        for path in (
            old,
            self.temp / f"muninn-tests-{os.getppid()}",
            self.temp / "muninn-tests-notes",
            self.temp / "Backup",
        ):
            path.mkdir()
        memory_disk.remove_leftovers()
        self.assertEqual(self.fake.detached(), [str(old)])
        self.assertFalse(old.exists())
        self.assertEqual(len(list(self.temp.iterdir())), 3)


class SuiteTest(MemoryDiskCase):
    """The suite puts its temporary files on the memory disk."""

    def run_suite(self) -> tuple[str | None, str]:
        """Run the suite with a fake ``main``.

        Returns:
            The TMPDIR value that ``main`` saw, and the printed text.
        """
        seen: list[str | None] = []

        def fake_main(argv: object) -> int:
            seen.append(os.environ.get("TMPDIR"))
            return 7

        with (
            mock.patch.dict(os.environ, {"TMPDIR": "/before"}),
            mock.patch.object(run_tests, "main", fake_main),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(run_tests.run_suite([]), 7)
            self.assertEqual(os.environ["TMPDIR"], "/before")
        return seen[0], output.getvalue()

    def test_tests_get_the_folder_of_the_disk(self) -> None:
        temp, output = self.run_suite()
        self.assertEqual(temp, str(self.temp / f"muninn-tests-{os.getpid()}"))
        self.assertEqual(output, "")

    def test_refused_disk_uses_the_usual_folder_and_says_so(self) -> None:
        self.use(FakeCommands("attach"))
        temp, output = self.run_suite()
        self.assertEqual(temp, "/before")
        self.assertIn("no memory disk", output)


if __name__ == "__main__":
    unittest.main()
