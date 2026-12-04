"""The default label of an export is the full name of the person.

Synthetic Codex rollouts, temp homes and a temp MUNINN_HOME only.
"""

from __future__ import annotations

import json
import pwd
import unittest
from unittest import mock

from tests.store_move_support import GIT_NAME, MoveCase


def account(gecos: str) -> pwd.struct_passwd:
    """Build a user account entry with a given full name field.

    Args:
        gecos: The ``pw_gecos`` field.

    Returns:
        The account entry.
    """
    return pwd.struct_passwd(
        ("someone", "*", 501, 20, gecos, "/nowhere", "/bin/sh")
    )


class ExportLabelTests(MoveCase):
    """The git name, then the account name, then the home folder."""

    def label(self, *argv: str, env: dict[str, str] | None = None) -> str:
        """Export to a new folder and return the label of the manifest.

        Args:
            *argv: More flags of ``export``.
            env: Variables over the test environment.

        Returns:
            The label in ``manifest.json``.
        """
        folder = self.tmp / f"export-{len(list(self.tmp.glob('export-*')))}"
        code, out, _ = self.muninn(
            "export", "--to", str(folder), *argv, env=env
        )
        self.assertEqual(code, 0, out)
        manifest = json.loads((folder / "manifest.json").read_text())
        return manifest["label"]

    def no_git_name(self) -> dict[str, str]:
        """Return an environment whose global git config has no name.

        Returns:
            Variables that point git at an empty global config.
        """
        empty = self.tmp / "empty-gitconfig"
        empty.write_text("")
        return {"GIT_CONFIG_GLOBAL": str(empty)}

    def test_the_git_name_is_the_default(self) -> None:
        self.assertEqual(self.label(), GIT_NAME)

    def test_label_still_overrides(self) -> None:
        self.assertEqual(self.label("--label", "Team"), "Team")

    def test_the_account_name_comes_next(self) -> None:
        found = account("Bea Example,Room 7,,")
        with mock.patch("pwd.getpwuid", return_value=found):
            label = self.label(env=self.no_git_name())
        self.assertEqual(label, "Bea Example")

    def test_the_home_folder_comes_last(self) -> None:
        with mock.patch("pwd.getpwuid", return_value=account("")):
            label = self.label(env=self.no_git_name())
        self.assertEqual(label, "homeA")


if __name__ == "__main__":
    unittest.main()
