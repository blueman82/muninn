"""Command handlers that move the store to another computer."""

from __future__ import annotations

from argparse import Namespace
from pathlib import Path

from muninn import cli_core, store_move
from muninn.cli_core import Env, Record, Result

__all__ = ["export_command", "import_command"]


def export_command(
    a: Namespace, env: Env, home: Path, record: Record
) -> Result:
    """Run ``muninn export --to DIR``."""
    try:
        out = store_move.export_bundle(
            home, Path(a.to).expanduser(), cli_core.WRITER_WAIT_S
        )
    except store_move.TargetExistsError:
        return 2, {"error": "export_target_exists"}
    record["counts"] = out["counts"]
    return 0, out


def import_command(
    a: Namespace, env: Env, home: Path, record: Record
) -> Result:
    """Run ``muninn import DIR``."""
    try:
        out = store_move.import_bundle(
            home, Path(a.dir).expanduser(), cli_core.WRITER_WAIT_S
        )
    except store_move.BundleInvalidError:
        return 2, {"error": "bundle_invalid"}
    except store_move.StoreExistsError:
        return 2, {"error": "store_exists"}
    record["counts"] = out["counts"] | {"aliases": out["aliases"]}
    return 0, out
