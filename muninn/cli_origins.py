"""Command handler for ``muninn origins``: the origins of the stored data."""

from __future__ import annotations

import sqlite3
from argparse import Namespace
from pathlib import Path

from muninn.cli_core import Env, Out, Record, Result, read_store
from muninn.origins import listing

__all__ = ["origins"]


def origins(a: Namespace, env: Env, home: Path, record: Record) -> Result:
    """Run ``muninn origins``: list each origin with its counts.

    The command only reads the store and takes no writer lock.

    Args:
        a: The parsed arguments (none are used).
        env: The caller's environment.
        home: The data home.
        record: The call log entry (nothing is added).

    Returns:
        Exit code 0 and ``{"origins": [...]}``.
    """

    def work(conn: sqlite3.Connection) -> Out:
        return listing(conn)

    out = read_store(home, work)
    return 0, out
