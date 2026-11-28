"""Find and run one bounded provider process; report a content-free outcome."""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

_POLL_S = 0.2


@dataclass(frozen=True)
class CallOutcome:
    """Carry stdout on success, or one error code and no output."""

    stdout: bytes
    error_code: str | None


def find_program(name: str) -> str | None:
    """Find a program on PATH, then in the usual user install places.

    The launchd job has a short PATH, so the usual places are needed.

    Args:
        name: Program name.

    Returns:
        The path, or None.
    """
    found = shutil.which(name)
    if found:
        return found
    for path in (
        Path.home() / ".local" / "bin" / name,
        Path("/opt/homebrew/bin") / name,
        Path("/usr/local/bin") / name,
    ):
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def run_call(
    argv: Sequence[str],
    prompt: bytes,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float,
    limit: int,
    stopping: Callable[[], bool] = lambda: False,
) -> CallOutcome:
    """Feed the prompt to the process and collect bounded stdout.

    Args:
        argv: Full command line.
        prompt: Bytes written to standard input.
        cwd: Working directory of the process.
        env: Complete process environment.
        timeout: Seconds before the process group is killed.
        limit: Largest accepted stdout size in bytes.
        stopping: Asked a few times each second; True ends the run.

    Returns:
        The outcome with one of the codes cli_missing, timeout, stopped,
        cli_failed or output_limit on failure.
    """
    try:
        proc = subprocess.Popen(
            list(argv),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=cwd,
            env=dict(env),
            start_new_session=True,
        )
    except OSError:
        return CallOutcome(b"", "cli_missing")
    deadline = time.monotonic() + timeout
    pending: bytes | None = prompt
    try:
        while True:
            try:
                out, _ = proc.communicate(pending, timeout=_POLL_S)
                break
            except subprocess.TimeoutExpired:
                pending = None
                if stopping():
                    return CallOutcome(b"", "stopped")
                if time.monotonic() >= deadline:
                    return CallOutcome(b"", "timeout")
    finally:
        # The process owns its group, so its own children end with it.
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
    if proc.returncode != 0:
        return CallOutcome(b"", "cli_failed")
    if len(out) > limit:
        return CallOutcome(b"", "output_limit")
    return CallOutcome(out, None)
