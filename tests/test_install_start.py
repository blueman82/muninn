"""bin/muninn-install starts the installer the same way on its two paths."""

from __future__ import annotations

import os
import shlex
import unittest
from pathlib import Path

from tests.install_wrapper_support import WrapperFixture, git

START = '-m install.installer "$@"'
SHA = "f" * 40
CALL = ("--repo", "/a b", "--sha", SHA, "--home", "")
DRY = ("--dry-run", *CALL)
REAL = (*CALL, "--fresh")
LATE_DRY = (*CALL, "--dry-run")


class StartTest(WrapperFixture):
    """Run the two paths that give all arguments to the installer."""

    def setUp(self) -> None:
        super().setUp()
        log = shlex.quote(self.log.as_posix())
        self.stub.write_text(
            "#!/bin/sh\n"
            'while [ "${1:-}" = -E ] || [ "${1:-}" = -s ] || '
            '[ "${1:-}" = -B ]; do shift; done\n'
            'if [ "$1" = "-c" ]; then exit "${PINNED_VERSION_RC:-0}"; fi\n'
            f"pwd -P >> {log}\n"
            f'echo "$PPID" >> {log}\n'
            f"printf '%s\\n' \"$@\" >> {log}\n"
            'exit "${STUB_RC:-0}"\n'
        )

    def checkout(self) -> Path:
        """Make a temporary checkout that has its own Git hooks path."""
        root = self.hook_repo()
        git(root, "config", "core.hooksPath", "custom-hooks")
        return root

    def test_one_change_applies_to_the_two_paths(self) -> None:
        for args in (DRY, REAL):
            with self.subTest(args=args):
                self.log.unlink(missing_ok=True)
                script = self.checkout() / "bin/muninn-install"
                source = script.read_text()
                self.assertIn(START, source)
                marked = '-m install.installer --marker "$@"'
                script.write_text(source.replace(START, marked, 1))
                result = self.run_wrapper(*args, script=script)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("--marker", self.argv().splitlines())

    def test_each_path_starts_the_installer_the_same_way(self) -> None:
        for args in (DRY, REAL):
            with self.subTest(args=args):
                self.log.unlink(missing_ok=True)
                root = self.checkout()
                script = root / "bin/muninn-install"
                result = self.run_wrapper(*args, script=script)
                self.assertEqual(result.returncode, 0, result.stderr)
                # The parent is this process only when the script uses exec.
                want = [str(root.resolve()), str(os.getpid())]
                want += ["-m", "install.installer", *args]
                self.assertEqual(self.argv().split("\n"), [*want, ""])

    def test_each_path_gives_the_exit_code_of_the_installer(self) -> None:
        for args in (DRY, REAL):
            with self.subTest(args=args):
                script = self.checkout() / "bin/muninn-install"
                result = self.run_wrapper(*args, script=script, rc=7)
                self.assertEqual(result.returncode, 7, result.stderr)

    def test_dry_run_path_stops_on_a_bad_runtime(self) -> None:
        script = self.checkout() / "bin/muninn-install"
        result = self.run_wrapper(
            *DRY,
            script=script,
            input="y\ny\n",
            extra_env={"PINNED_VERSION_RC": "1"},
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("no setup was run", result.stderr)
        self.assertEqual(self.argv(), "")

    def test_other_path_stops_on_a_bad_runtime(self) -> None:
        script = self.checkout() / "bin/muninn-install"
        result = self.run_wrapper(
            *REAL,
            script=script,
            input="n\n",
            extra_env={"PINNED_VERSION_RC": "1"},
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("setup declined", result.stderr)
        self.assertEqual(self.argv(), "")

    def test_only_a_real_run_does_the_git_hook_step(self) -> None:
        for args, wanted in ((DRY, False), (LATE_DRY, False), (REAL, True)):
            with self.subTest(args=args):
                script = self.checkout() / "bin/muninn-install"
                result = self.run_wrapper(*args, script=script)
                self.assertEqual(result.returncode, 0, result.stderr)
                found = "Git hooks path left unchanged" in result.stderr
                self.assertEqual(found, wanted, result.stderr)


if __name__ == "__main__":
    unittest.main()
