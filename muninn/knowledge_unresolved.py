"""List the open questions of current knowledge."""

from __future__ import annotations

import sqlite3

from muninn.knowledge_models import Scope, UnresolvedId
from muninn.knowledge_read import scope_allowed
from muninn.knowledge_scope import scope_applies

__all__ = ["unresolved_ids"]


def unresolved_ids(
    conn: sqlite3.Connection, scope: Scope
) -> list[UnresolvedId]:
    """List open questions affecting retained current applicable revisions.

    Args:
        conn: Open store connection.
        scope: The mapped project, or global scope.

    Returns:
        The ids of the open questions of local knowledge, sorted.
    """
    if not scope_allowed(conn, scope):
        return []
    rows = conn.execute(
        "SELECT DISTINCT u.id,v.scope_json FROM unresolved u,"
        "json_each(u.affected_json) a JOIN knowledge k "
        "ON k.id=json_extract(a.value,'$.knowledge_id') "
        "JOIN knowledge_version v ON v.knowledge_id=k.id "
        "AND v.revision=k.current_revision "
        "WHERE u.state='open' AND k.state!='erased' "
        "AND instr(k.id,'@')=0 "
        "AND v.revision=json_extract(a.value,'$.revision') ORDER BY u.id"
    )
    return sorted(
        {
            row["id"]
            for row in rows
            if scope_applies(
                Scope.model_validate_json(row["scope_json"]), scope
            )
        }
    )
