"""Residue scans need not read empty files, including native locked ranges."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from typing import BinaryIO
from unittest import mock

from muninn import platform_io
from muninn.erase_residue import residue_scan


class EmptyFileScanTests(unittest.TestCase):
    """Empty files cannot hold a needle; all nonempty files stay covered."""

    def test_empty_file_is_not_read_and_nonempty_file_is_scanned(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            empty = home / "empty"
            empty.touch()
            (home / "state").write_bytes(b"retained canary")
            real = platform_io.open_regular

            def read(
                path: Path,
                *,
                root: Path | None = None,
                expected: os.stat_result | None = None,
            ) -> BinaryIO:
                if path == empty:
                    raise PermissionError("synthetic mandatory range lock")
                return real(path, root=root, expected=expected)

            with mock.patch.object(platform_io, "open_regular", read):
                self.assertEqual(residue_scan(home, [b"canary"]), ["state"])

    def test_changed_descriptor_identity_is_listed_and_not_read(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp) / "private"
            platform_io.ensure_private_dir(home)
            path, replacement = home / "state", Path(temp) / "replacement"
            path.write_bytes(b"original canary")
            replacement.write_bytes(b"replacement canary")
            original_open = platform_io.open_regular

            def swap(
                source: Path,
                *,
                root: Path | None = None,
                expected: os.stat_result | None = None,
            ) -> BinaryIO:
                replacement.replace(source)
                return original_open(source, root=root, expected=expected)

            with mock.patch.object(platform_io, "open_regular", swap):
                self.assertEqual(residue_scan(home, [b"canary"]), ["state"])

    def test_a_file_that_cannot_be_read_is_listed(self) -> None:
        """The scan goes on to the files after it."""
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            for name in ("a", "b", "c"):
                (home / name).write_bytes(b"clean")
            (home / "d").write_bytes(b"canary")
            (home / "b").chmod(0)
            self.assertEqual(residue_scan(home, [b"canary"]), ["b", "d"])

    def test_a_file_that_is_gone_is_not_listed(self) -> None:
        """It can go before ``lstat`` or before the open."""
        real_open, real_stat = platform_io.open_regular, Path.lstat

        def gone_at_open(
            path: Path,
            *,
            root: Path | None = None,
            expected: os.stat_result | None = None,
        ) -> BinaryIO:
            if path.name == "a":
                path.unlink()
            return real_open(path, root=root, expected=expected)

        def gone_at_stat(path: Path) -> os.stat_result:
            if path.name == "a":
                path.unlink(missing_ok=True)
            return real_stat(path)

        for owner, name, change in (
            (platform_io, "open_regular", gone_at_open),
            (Path, "lstat", gone_at_stat),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as temp:
                home = Path(temp)
                for file in ("a", "b"):
                    (home / file).write_bytes(b"canary")
                with mock.patch.object(owner, name, change):
                    self.assertEqual(residue_scan(home, [b"canary"]), ["b"])
                self.assertFalse((home / "a").exists())
