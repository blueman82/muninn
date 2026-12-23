"""Give the test suite a temporary folder on a memory disk.

The store and the installer flush each write to the drive, so on a usual disk
the tests mostly wait for the drive. A memory disk has no such wait.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import tempfile
from collections.abc import Generator
from pathlib import Path

PREFIX = "muninn-tests-"
# 2 GiB in sectors of 512 bytes. The disk takes memory only as files fill it.
SECTORS = 4 * 1024 * 1024
COMMAND_SECONDS = 60


def _run(*argv: str) -> str:
    """Run one macOS disk command and return its output."""
    done = subprocess.run(
        argv,
        check=True,
        capture_output=True,
        text=True,
        timeout=COMMAND_SECONDS,
    )
    return done.stdout


def _detach(target: str, folder: Path) -> None:
    """Remove a memory disk, if there is one, and its folder."""
    if target:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            _run("hdiutil", "detach", target, "-force")
    with contextlib.suppress(OSError):
        folder.rmdir()


def _process_runs(pid: int) -> bool:
    """Tell whether a process with this id exists."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def remove_leftovers() -> None:
    """Remove each memory disk of a test run that a kill signal ended."""
    for folder in Path(tempfile.gettempdir()).glob(f"{PREFIX}*"):
        pid = folder.name.removeprefix(PREFIX)
        if pid.isdecimal() and not _process_runs(int(pid)):
            _detach(str(folder), folder)


@contextlib.contextmanager
def memory_folder() -> Generator[Path | None]:
    """Mount a memory disk for one test run and remove it at the end.

    The disk has no file owners, so other users could open a disk in
    ``/Volumes``. The temporary folder of the user is private, so the disk
    is mounted there.

    Yields:
        The folder of the disk, or None when macOS refuses the disk, for
        example in a sandbox. Then the caller uses the usual disk.
    """
    remove_leftovers()
    name = f"{PREFIX}{os.getpid()}"
    folder = Path(tempfile.gettempdir()) / name
    device = ""
    try:
        try:
            folder.mkdir(mode=0o700)
            device = _run(
                "hdiutil", "attach", "-nomount", f"ram://{SECTORS}"
            ).strip()
            _run("diskutil", "erasevolume", "APFS", name, device)
            _run("diskutil", "unmount", name)
            _run(
                "diskutil",
                "mount",
                "nobrowse",
                "-mountPoint",
                str(folder),
                name,
            )
            mounted = True
        except (OSError, subprocess.SubprocessError):
            mounted = False
        yield folder if mounted else None
    finally:
        _detach(device, folder)
