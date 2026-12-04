"""The URL of the remote ``origin`` of a repository scope."""

from __future__ import annotations

import os
import subprocess

__all__ = ["normalize", "remote_url"]


def remote_url(repo: str) -> str | None:
    """Read the URL of the remote ``origin`` of a repository.

    Args:
        repo: The repository folder (the key of a git scope).

    Returns:
        The URL, or None when Git, the folder or the remote is missing.
    """
    # An inherited GIT_DIR would override ``-C`` and answer for another repo.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        done = subprocess.run(
            ["git", "-C", repo, "config", "--get", "remote.origin.url"],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            close_fds=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    url = done.stdout.strip()
    return url if done.returncode == 0 and url else None


def normalize(url: str) -> str:
    """Make two spellings of one remote URL equal.

    The text loses its spaces, a last ``/`` and a last ``.git``, and gets
    lower case.

    Args:
        url: A remote URL.

    Returns:
        The normal form.
    """
    text = url.strip().removesuffix("/").removesuffix(".git")
    return text.lower()
