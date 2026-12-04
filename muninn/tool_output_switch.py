"""The owner switch for new copies of tool output.

The switch is the file ``tool-output.off`` in the data folder. With no file,
Muninn keeps tool output. The raw line archive keeps each line either way.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from muninn import platform_io

OFF_FILE = "tool-output.off"


def enabled(home: Path) -> bool:
    """Tell whether Muninn makes new ``tool_output`` events.

    Args:
        home: Data directory.

    Returns:
        False when the switch file exists.
    """
    return not (home / OFF_FILE).exists()


def enabled_for(conn: sqlite3.Connection) -> bool:
    """Tell whether Muninn makes new ``tool_output`` events for a store.

    Args:
        conn: A connection to the store file in the data directory.

    Returns:
        False when the switch file is beside the store file.
    """
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    return enabled(Path(path).parent) if path else True


def set_enabled(home: Path, on: bool) -> None:
    """Turn new copies of tool output on or off.

    Args:
        home: Data directory.
        on: True removes the switch file. False makes it with mode 0600.
    """
    path = home / OFF_FILE
    if on:
        path.unlink(missing_ok=True)
        return
    platform_io.ensure_private_dir(home)
    os.close(platform_io.open_private(path, os.O_CREAT | os.O_WRONLY))
