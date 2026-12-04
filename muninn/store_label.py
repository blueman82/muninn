"""The default label of an export: the full name of the person."""

from __future__ import annotations

import os
import pwd
import subprocess
from pathlib import Path

__all__ = ["default_label"]


def _git_name() -> str:
    """Read ``user.name`` from the global git config, or give ``""``."""
    try:
        done = subprocess.run(
            ["git", "config", "--global", "--get", "user.name"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            close_fds=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _account_name() -> str:
    """Read the first comma field of the full name of the user account."""
    try:
        gecos = pwd.getpwuid(os.getuid()).pw_gecos
    except KeyError:  # the user id has no account entry
        return ""
    return gecos.split(",")[0].strip()


def default_label(home_folder: Path) -> str:
    """Pick the label of an export that has no ``--label``.

    Args:
        home_folder: The home folder of the user.

    Returns:
        The global git name, else the account name, else the name of the
        home folder.
    """
    return _git_name() or _account_name() or home_folder.name
