"""Map the scopes of a bundle to the scopes of this store."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any, cast

from muninn import scope_remote

__all__ = ["map_scopes"]


def _local_urls(conn: sqlite3.Connection) -> dict[str, int]:
    """Map the normal remote URL of each local git scope to its id."""
    found: dict[str, int] = {}
    for ident, key in conn.execute(
        "SELECT id, key FROM main.scope WHERE kind = 'git' ORDER BY id"
    ).fetchall():
        url = scope_remote.remote_url(key)
        if url is not None:
            found.setdefault(scope_remote.normalize(url), ident)
    return found


def _remotes(manifest: dict[str, Any]) -> dict[str, str]:
    """Return the scope key to remote URL map of a manifest."""
    raw: object = manifest.get("remotes")
    if not isinstance(raw, dict):
        return {}
    named = cast("dict[str, object]", raw)
    return {k: v for k, v in named.items() if isinstance(v, str)}


def map_scopes(
    conn: sqlite3.Connection, manifest: dict[str, Any]
) -> tuple[int, int]:
    """Fill the temp table ``m_scope`` with bundle scope id to local id.

    A scope of the bundle maps to a local git scope with the same remote
    URL, then to the local scope at the same path under the home folder,
    then to the local scope with the same key. Else it becomes a new scope
    with an alias row for its path under the local home folder.

    Args:
        conn: Writer connection in the merge transaction, with the bundle
            attached as ``b``.
        manifest: The checked manifest of the bundle.

    Returns:
        The number of mapped scopes and the number of new scopes.
    """
    old = manifest.get("home")
    old_home = old if isinstance(old, str) else None
    new_home = str(Path.home().resolve())
    remotes = _remotes(manifest)
    by_key = {
        key: ident
        for ident, key in conn.execute("SELECT id, key FROM main.scope")
    }
    by_url = _local_urls(conn) if remotes else {}
    conn.execute(
        "CREATE TEMP TABLE m_scope(bid INTEGER PRIMARY KEY,"
        " lid INTEGER NOT NULL)"
    )
    mapped = new = 0
    for bid, key, label, kind in conn.execute(
        "SELECT id, key, label, kind FROM b.scope ORDER BY id"
    ).fetchall():
        moved = None
        if old_home and key.startswith(old_home + os.sep):
            moved = new_home + key[len(old_home) :]
        target = None
        if kind == "git" and key in remotes:
            target = by_url.get(scope_remote.normalize(remotes[key]))
        if target is None and moved is not None:
            target = by_key.get(moved)
        if target is None:
            target = by_key.get(key)
        if target is None:
            target = conn.execute(
                "INSERT INTO main.scope(key, label, kind) VALUES (?, ?, ?)",
                (key, label, kind),
            ).lastrowid
            by_key[key] = target
            new += 1
            if moved is not None:
                conn.execute(
                    "INSERT OR IGNORE INTO main.scope_path(cwd, scope_id,"
                    " method) VALUES (?, ?, 'alias')",
                    (moved, target),
                )
        else:
            mapped += 1
        conn.execute("INSERT INTO m_scope VALUES (?, ?)", (bid, target))
    return mapped, new
