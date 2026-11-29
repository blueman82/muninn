"""Check the run folder of each learning run."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from tests.learner_run_support import LearnerRunCase
from tests.test_classify import reply, user_msg


class FolderTests(LearnerRunCase):
    """Each run starts in its own empty temp folder."""

    def two_runs(self, provider: str) -> list[dict[str, Any]]:
        """Learn two parts of one session with the given provider."""
        path = self.queue("use zebra storage", "ok")
        self.provider(provider)
        self.drain()
        self.append(path, [user_msg(3, "use tabs"), reply(4, "ok")])
        self.run_ingest()
        self.drain()
        runs = self.runs()
        self.assertEqual(len(runs), 2)
        return runs

    def assert_new_empty_folders(self, provider: str) -> None:
        """Require two different empty folders below the temp folder."""
        runs = self.two_runs(provider)
        temp = Path(tempfile.gettempdir()).resolve()
        for run in runs:
            self.assertEqual(run["files"], [])
            folder = Path(run["cwd"]).resolve()
            self.assertTrue(folder.is_relative_to(temp), folder)
            self.assertNotEqual(folder, temp)
        self.assertNotEqual(runs[0]["cwd"], runs[1]["cwd"])

    def test_each_claude_run_has_a_new_empty_folder(self) -> None:
        self.assert_new_empty_folders("claude")

    def test_each_codex_run_has_a_new_empty_folder(self) -> None:
        self.assert_new_empty_folders("codex")
