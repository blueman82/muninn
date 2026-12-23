"""Run the unittest modules in parallel processes.

``python3.13 -m tools.run_tests [-j N] [--timeout SECONDS]`` runs the tests of
``python3.13 -m unittest discover -s tests -t .``. Each test module runs in its
own interpreter, so tests never share process state; threads only supervise the
subprocesses. Threads inside one interpreter would not help: the suite is
Python code under the GIL plus process start-up, and the tests use temporary
directories and their own subprocesses, which is safe to run side by side.
"""

from __future__ import annotations

import argparse
import functools
import math
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from tools.memory_disk import memory_folder
from tools.test_process import CANCELLED_EXIT, TIMEOUT_EXIT, execute

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_JOBS_CAP = 4
DEFAULT_TIMEOUT = 600.0
# unittest exits 5 for a module that defines no tests (a re-export shim).
NO_TESTS_EXIT = 5
RAN = re.compile(r"^Ran (\d+) tests? in ", re.M)
# Variables git exports to a hook. Committing from a linked worktree sets them
# to paths inside the shared .git, and a test that runs `git init` in a temp
# directory would then flip the real repository's core.bare to true.
GIT_REPO_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_PREFIX",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_QUARANTINE_PATH",
    "GIT_NAMESPACE",
)


@dataclass(frozen=True)
class ModuleResult:
    """The outcome of running one test module.

    Attributes:
        module: Dotted module name, such as ``tests.test_store``.
        returncode: The interpreter's exit status.
        ran: How many tests unittest reported running.
        seconds: Wall-clock time for the module.
        output: Combined standard output and standard error.
    """

    module: str
    returncode: int
    ran: int
    seconds: float
    output: str


def test_modules(root: Path = ROOT) -> list[str]:
    """List the test modules unittest discovery would load.

    Args:
        root: Repository root.

    Returns:
        Dotted names of every ``tests/test_*.py`` file, sorted.
    """
    return sorted(
        f"tests.{p.stem}" for p in (root / "tests").glob("test_*.py")
    )


def parse_ran(output: str) -> int:
    """Read the test count from unittest's summary line.

    Args:
        output: Text printed by ``python -m unittest``.

    Returns:
        The number after ``Ran``, or 0 when there is no summary line.
    """
    match = RAN.search(output)
    return int(match[1]) if match else 0


def clean_environment(env: Mapping[str, str]) -> dict[str, str]:
    """Copy an environment without the variables that locate a git repository.

    Args:
        env: The environment to copy, normally ``os.environ``.

    Returns:
        The same variables minus ``GIT_REPO_VARS``.
    """
    return {k: v for k, v in env.items() if k not in GIT_REPO_VARS}


def run_module(
    module: str,
    root: Path = ROOT,
    timeout: float = DEFAULT_TIMEOUT,
    cancel: threading.Event | None = None,
) -> ModuleResult:
    """Run one test module in a fresh interpreter.

    Args:
        module: Dotted module name.
        root: Directory to run in, so ``tests`` is importable.
        timeout: Finite positive execution limit in seconds.
        cancel: Optional shared signal to stop active and queued modules.

    Returns:
        The module's result.
    """
    start = time.monotonic()
    validate_timeout(timeout)
    try:
        code, output, interrupted = execute(
            (sys.executable, "-m", "unittest", module),
            root,
            clean_environment(os.environ),
            timeout,
            cancel if cancel is not None else threading.Event(),
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        interrupted = False
        code, output = (
            127,
            f"{module}: launch failed or cleanup failed: {error}\n",
        )
    if interrupted and code == TIMEOUT_EXIT:
        output += f"\n{module}: timed out after {timeout:g}s\n"
    elif interrupted and code == CANCELLED_EXIT:
        output += f"\n{module}: cancelled\n"
    if code not in (0, NO_TESTS_EXIT):
        print(f"tests: failed {module}", flush=True)
    return ModuleResult(
        module,
        code,
        parse_ran(output),
        time.monotonic() - start,
        output,
    )


def default_jobs() -> int:
    """Pick a worker count: the CPU count, capped to leave the machine usable.

    Returns:
        At least 1 and at most ``DEFAULT_JOBS_CAP``.
    """
    return max(1, min(os.cpu_count() or 1, DEFAULT_JOBS_CAP))


def run_all(
    modules: Sequence[str],
    jobs: int,
    root: Path = ROOT,
    timeout: float = DEFAULT_TIMEOUT,
) -> list[ModuleResult]:
    """Run every module, ``jobs`` at a time.

    Args:
        modules: Dotted module names.
        jobs: Maximum number of interpreters running at once.
        root: Directory to run in.
        timeout: Finite positive per-module execution limit in seconds.

    Returns:
        One result per module, in the order given.
    """
    validate_timeout(timeout)
    cancel = threading.Event()
    pool = ThreadPoolExecutor(max_workers=jobs)
    try:
        return list(
            pool.map(
                functools.partial(
                    run_module, root=root, timeout=timeout, cancel=cancel
                ),
                modules,
            )
        )
    finally:
        cancel.set()
        pool.shutdown(wait=True, cancel_futures=True)


def validate_timeout(value: float) -> float:
    """Require a finite positive module timeout.

    Args:
        value: Requested execution limit in seconds.

    Returns:
        The validated timeout.

    Raises:
        ValueError: If the timeout is nonfinite or not positive.
    """
    if not math.isfinite(value) or value <= 0:
        raise ValueError("timeout must be finite and greater than zero")
    return value


def timeout_argument(value: str) -> float:
    """Validate a timeout supplied through argparse.

    Args:
        value: Command-line number of seconds.

    Returns:
        A finite positive timeout.

    Raises:
        argparse.ArgumentTypeError: If the argument is invalid.
    """
    try:
        return validate_timeout(float(value))
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def passed(result: ModuleResult) -> bool:
    """Say whether a module's run counts as a pass.

    Args:
        result: One module's result.

    Returns:
        True for exit 0, and for exit 5 when the module simply has no tests.
    """
    return result.returncode == 0 or (
        result.returncode == NO_TESTS_EXIT and result.ran == 0
    )


def report(results: Sequence[ModuleResult], seconds: float) -> int:
    """Print failures and a summary.

    Args:
        results: Every module's result.
        seconds: Wall-clock time for the whole run.

    Returns:
        0 when every module passed and at least one test ran, else 1.
    """
    failed = [r for r in results if not passed(r)]
    for result in failed:
        print(f"=== {result.module} (exit {result.returncode})")
        print(result.output.rstrip())
    total = sum(r.ran for r in results)
    print(
        f"tests: ran {total} in {len(results)} modules in {seconds:.1f}s; "
        f"{len(failed)} module(s) failed"
    )
    return 1 if failed or total == 0 else 0


def main(argv: Sequence[str] | None = None) -> int:
    """Run the whole suite in parallel.

    Args:
        argv: Command-line arguments; defaults to ``sys.argv``.

    Returns:
        0 when every test passed, otherwise 1.
    """
    parser = argparse.ArgumentParser(prog="tools.run_tests")
    parser.add_argument("-j", "--jobs", type=int, default=default_jobs())
    parser.add_argument(
        "--timeout",
        type=timeout_argument,
        default=DEFAULT_TIMEOUT,
        help="maximum seconds per module (default: %(default)g)",
    )
    args = parser.parse_args(argv)
    start = time.monotonic()
    try:
        results = run_all(
            test_modules(), max(1, args.jobs), timeout=args.timeout
        )
    except KeyboardInterrupt:
        print("tests: cancelled", file=sys.stderr)
        return CANCELLED_EXIT
    return report(results, time.monotonic() - start)


def run_suite(argv: Sequence[str] | None = None) -> int:
    """Run ``main`` with the temporary files of the tests on a memory disk.

    Args:
        argv: Command-line arguments; defaults to ``sys.argv``.

    Returns:
        The exit code of ``main``.
    """
    usual = os.environ.get("TMPDIR")
    with memory_folder() as folder:
        if folder is None:
            print("tests: no memory disk, so the tests use the usual disk")
            return main(argv)
        os.environ["TMPDIR"] = str(folder)
        try:
            return main(argv)
        finally:
            if usual is None:
                del os.environ["TMPDIR"]
            else:
                os.environ["TMPDIR"] = usual


if __name__ == "__main__":
    sys.exit(run_suite())
