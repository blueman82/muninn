"""Command handlers that move the store to another computer."""

from __future__ import annotations

from argparse import Namespace
from pathlib import Path

from muninn import cli_core, store_merge, store_move
from muninn.cli_core import Env, Out, Record, Result

__all__ = ["export_command", "import_command"]


def export_command(
    a: Namespace, env: Env, home: Path, record: Record
) -> Result:
    """Run ``muninn export --to DIR``."""
    try:
        out = store_move.export_bundle(
            home,
            Path(a.to).expanduser(),
            cli_core.WRITER_WAIT_S,
            a.label,
        )
    except store_move.TargetExistsError:
        return 2, {"error": "export_target_exists"}
    record["counts"] = out["counts"]
    return 0, out


def _invalid(err: store_move.BundleInvalidError) -> Out:
    """Return the answer for a bad bundle, with the release to install."""
    out: Out = {"error": "bundle_invalid"}
    if err.release:
        out["release"] = err.release
    return out


def _merge(a: Namespace, home: Path, bundle: Path, record: Record) -> Result:
    """Run ``muninn import DIR --merge``."""
    try:
        out = store_merge.merge_bundle(
            home, bundle, a.label, cli_core.WRITER_WAIT_S
        )
    except store_move.BundleInvalidError as invalid:
        return 2, _invalid(invalid)
    except store_merge.BundleIsLocalError:
        return 2, {"error": "bundle_is_local"}
    record["counts"] = out["added"] | {
        "removed_events": out["removed"]["events"]
    }
    return 0, out


def import_command(
    a: Namespace, env: Env, home: Path, record: Record
) -> Result:
    """Run ``muninn import DIR`` or ``muninn import DIR --merge``."""
    bundle = Path(a.dir).expanduser()
    if a.merge:
        return _merge(a, home, bundle, record)
    try:
        out = store_move.import_bundle(home, bundle, cli_core.WRITER_WAIT_S)
    except store_move.BundleInvalidError as invalid:
        return 2, _invalid(invalid)
    except store_move.StoreExistsError:
        return 2, {"error": "store_exists"}
    record["counts"] = out["counts"] | {"aliases": out["aliases"]}
    return 0, out
