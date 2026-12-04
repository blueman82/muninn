"""Read checked knowledge scope without new authority."""

from __future__ import annotations

import sqlite3
from argparse import Namespace

from muninn import origin as oid
from muninn import origins
from muninn.cli_core import Env, current_dir
from muninn.knowledge_models import KnowledgeView, Scope
from muninn.query.answers import knowledge_scopes
from muninn.scope import scope_ids_for_read


def view_entry(
    conn: sqlite3.Connection, view: KnowledgeView
) -> dict[str, object]:
    """Render a knowledge view with the origin of its data.

    The stored ``origin`` of a view says who wrote it (``review`` or
    ``proposal``). The answer keeps that as ``creation`` because ``origin``
    names whose data the entry is.

    Args:
        conn: A store connection.
        view: The knowledge view.

    Returns:
        The JSON-ready view with ``origin`` and ``origin_label``.
    """
    entry: dict[str, object] = view.model_dump(mode="json")
    entry["creation"] = entry["origin"]
    origin = oid.of_id(view.id)
    entry["origin"] = origin
    entry["origin_label"] = origins.labels(conn).get(origin, origin)
    return entry


def scopes(conn: sqlite3.Connection, a: Namespace, env: Env) -> list[Scope]:
    """Resolve permitted mapped project/task scopes without writing paths."""
    ids = scope_ids_for_read(conn, current_dir(env))
    return knowledge_scopes(
        conn, ids, getattr(a, "all_projects", False), getattr(a, "task", None)
    )
