"""A schema 2 or schema 3 store gets one fixed step and stays unchanged.

The code knows schema 4 and 5. Each store here is a small stand-in with
the old format marker. Temp MUNINN_HOME only.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from muninn import hook_status, obs, store, store_copy
from tests.cli_support import CliCase, fake_run

DETAIL = (
    "cutover_required."
    " Install release cfd04b4 first, then install this release."
)
# The layout of a fresh store. A store that the upgrade moved from schema 4
# has the same layout.
SCHEMA_5_SHAPE = (
    "ff073c6748bd90ee39c708fe445b003c0d958d68bec621e1727d474a280e7bcb"
)
# The layout of a schema 4 store. Only the upgrade accepts it.
SCHEMA_4_SHAPE = (
    "d61cabea7dbfe5561140b0bf7d37a897ec79ea6f2cc94b0dba17996e7e5b5a07"
)
# The layouts that schema-2 stores had. The rebuild must not accept them.
OLD_SCHEMA_2_SHAPES = (
    "ec7fd6d4a91b3ac65fe10b54ecdd36372213a0427cb6cab0d4e2400f613be1e9",
    "37baee7221debd915fe5ba1ee2ba88ff3dea7f3f3a8bf6c219f5b7d6df01f06f",
    "6f6dc97dce9dd9ce09ef4429b10f7d70245826b2d4b132c28e4676e21bdf91c8",
)
GONE = (
    "muninn.store_migrate",
    "install.pre_upgrade",
    "tests.store_v2_support",
    "tests.store_v2_knowledge",
    "tests.store_v3_support",
    "tests.test_store_migrate",
    "tests.test_store_v4_migrate",
)


def old_store(path: Path, version: int, marked: bool = True) -> None:
    """Write a small store with an old version and its format marker.

    Args:
        path: The database file. Its folder must exist.
        version: The ``user_version`` and the marker version.
        marked: False leaves out the marker table.
    """
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE retained (text TEXT)")
        conn.execute("INSERT INTO retained VALUES ('untouched')")
        if marked:
            conn.execute("CREATE TABLE store_meta(singleton,format,version)")
            conn.execute(
                "INSERT INTO store_meta VALUES (1,'muninn-knowledge',?)",
                (version,),
            )
        conn.execute(f"PRAGMA user_version={version}")
        conn.commit()
    path.chmod(0o600)


def shape(conn: sqlite3.Connection) -> str:
    """Hash the ordered schema rows of a store.

    Args:
        conn: Any connection to the store.

    Returns:
        The hex SHA-256 of the rows.
    """
    rows = [
        tuple(row)
        for row in conn.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_schema "
            "WHERE sql IS NOT NULL ORDER BY type,name"
        )
    ]
    encoded = json.dumps(rows, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


class OldSchemaCase(unittest.TestCase):
    """A temp home with no store yet."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "home"
        store.ensure_private_dir(self.home)
        self.db = store.db_path(self.home)

    def refusal(self, opener: str) -> str:
        """Open the store with one opener and return the refusal text.

        Args:
            opener: ``connect_ro`` or ``connect_rw``.

        Returns:
            The text of the ``StoreUnavailableError``.
        """
        connect = getattr(store, opener)
        with self.assertRaises(store.StoreUnavailableError) as caught:
            connect(self.db).close()
        return str(caught.exception)


class OldSchemaTests(OldSchemaCase):
    """Readers and writers refuse an old store and leave it as it was."""

    def test_old_marked_store_gets_the_step_and_stays_unchanged(
        self,
    ) -> None:
        for version in (2, 3):
            for opener in ("connect_ro", "connect_rw"):
                with self.subTest(version=version, opener=opener):
                    self.db.unlink(missing_ok=True)
                    old_store(self.db, version)
                    before = self.db.read_bytes()
                    self.assertEqual(self.refusal(opener), DETAIL)
                    self.assertEqual(self.db.read_bytes(), before)
                    self.assertEqual(
                        sorted(p.name for p in self.home.iterdir()),
                        ["muninn.sqlite"],
                    )

    def test_store_without_the_marker_keeps_the_bare_code(self) -> None:
        old_store(self.db, 3, marked=False)
        before = self.db.read_bytes()
        for opener in ("connect_ro", "connect_rw"):
            with self.subTest(opener=opener):
                self.assertEqual(self.refusal(opener), "cutover_required")
        self.assertEqual(self.db.read_bytes(), before)

    def test_hook_keeps_the_finite_code(self) -> None:
        old_store(self.db, 3)
        message = self.refusal("connect_ro")
        self.assertEqual(message, DETAIL)
        self.assertEqual(hook_status.store_reason(message), "cutover_required")

    def test_doctor_reports_the_step(self) -> None:
        old_store(self.db, 2)
        with mock.patch.object(obs, "run", fake_run()):
            report = obs.doctor(self.home, {"HOME": "/x"})
        checks = {c["check"]: c for c in report["checks"]}
        self.assertIs(checks["store_readable"]["ok"], False)
        self.assertEqual(checks["store_readable"]["detail"], DETAIL)

    def test_fresh_store_has_the_schema_5_layout(self) -> None:
        with contextlib.closing(store.connect_rw(self.db)) as conn:
            self.assertEqual(shape(conn), SCHEMA_5_SHAPE)
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(version, store.SCHEMA_VERSION)
        self.assertEqual(version, 5)

    def test_migration_code_and_old_fixtures_are_gone(self) -> None:
        self.assertIsNotNone(importlib.util.find_spec("muninn.store"))
        for name in GONE:
            with self.subTest(name=name):
                self.assertIsNone(importlib.util.find_spec(name))

    def test_rebuild_refuses_a_marked_schema_2_source(self) -> None:
        old_store(self.db, 2)
        before = self.db.read_bytes()
        uri = self.db.as_uri() + "?mode=ro"
        with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
            layouts = (shape(conn), SCHEMA_4_SHAPE, *OLD_SCHEMA_2_SHAPES)
            for layout in layouts:
                with self.subTest(layout=layout):
                    with (
                        mock.patch.object(
                            store_copy, "fingerprint", return_value=layout
                        ),
                        self.assertRaises(ValueError) as caught,
                    ):
                        store_copy.validate_source(conn)
                    self.assertEqual(
                        str(caught.exception), "cutover_source_mismatch"
                    )
        self.assertEqual(self.db.read_bytes(), before)


class OldSchemaCliTests(CliCase):
    """A CLI call on an old store answers with the step and logs it."""

    def test_cli_answer_and_call_log_hold_the_step(self) -> None:
        self.conn.close()
        db = store.db_path(self.home)
        db.unlink()
        old_store(db, 3)
        before = db.read_bytes()
        code, out, _ = self.muninn("search", "x")
        self.assertEqual(code, 4)
        self.assertEqual(out["error"], "store_unavailable")
        self.assertEqual(out["detail"], DETAIL)
        logs = (self.home / "calls.jsonl").read_text()
        record = json.loads(logs.splitlines()[-1])
        self.assertEqual(record["error"], "store_unavailable")
        self.assertEqual(record["detail"], DETAIL)
        self.assertEqual(db.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
