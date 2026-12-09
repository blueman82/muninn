"""Rehearse upgrade, rollback and uninstall with monitoring."""

from __future__ import annotations

import unittest

from install import installer as co
from install import uninstall as un
from install.context import StepFailedError
from tests.monitoring_install_support import (
    PASSWORD,
    MonitoringCase,
    rendered,
)

ALERTS = b'{"at": 1, "codes": ["poller_stale"]}'


class StepOrderTest(unittest.TestCase):
    """The monitoring step runs once the poller runs."""

    def test_steps_run_after_the_poller_start_and_before_verify(self) -> None:
        cases = (
            (co.FRESH_STEPS, "start_new"),
            (co.UPGRADE_STEPS, "restart"),
        )
        for steps, start in cases:
            names = [step.__name__ for step in steps]
            with self.subTest(start=start):
                self.assertEqual(names.count("set_monitoring"), 1)
                at = names.index("set_monitoring")
                self.assertLess(names.index(start), at)
                self.assertLess(at, names.index("verify"))


class UpgradeTest(MonitoringCase):
    """An upgrade restarts the metrics job and keeps the owner files."""

    def test_upgrade_restarts_the_metrics_job(self) -> None:
        self.fresh(True)
        before = self.fake.pid
        self.upgrade(True)
        self.assertTrue(self.fake.loaded)
        self.assertGreater(self.fake.pid, before)
        self.assertTrue((self.data / "monitoring.on").exists())
        self.assertTrue(self.plist.exists())

    def test_upgrade_with_no_answer_keeps_monitoring_on(self) -> None:
        self.fresh(True)
        sha = self.commit("v9")
        code, asked = self.run_entry(self.ctx(upgrade=True), None, sha)
        self.assertEqual(code, 0)
        self.assertEqual(asked, [])
        self.assertTrue((self.data / "monitoring.on").exists())
        self.assertTrue(self.plist.exists())
        self.assertTrue(self.fake.loaded)

    def test_second_install_keeps_owner_files_and_replaces_the_dashboard(
        self,
    ) -> None:
        self.fresh(True)
        scrape = self.folder / "prometheus.yml"
        scrape.write_bytes(scrape.read_bytes() + b"# mine\n")
        mine = scrape.read_bytes()
        board = self.folder / "dashboards/muninn.json"
        board.write_bytes(b"{}")
        password = (self.folder / PASSWORD).read_bytes()
        self.w.out.clear()
        self.upgrade(True)
        self.assertEqual(scrape.read_bytes(), mine)
        self.assertIn(str(scrape), self.said())
        expected = rendered(self.home, "dashboards/muninn.json")
        self.assertEqual(board.read_bytes(), expected)
        self.assertEqual((self.folder / PASSWORD).read_bytes(), password)


class RollbackTest(MonitoringCase):
    """A failed run puts monitoring back as it was before the run."""

    def test_failed_fresh_install_removes_the_metrics_job(self) -> None:
        self.w.fake.doctor = 1
        with self.assertRaises(StepFailedError):
            self.fresh(True)
        self.assertFalse(self.plist.exists())
        self.assertFalse(self.fake.loaded)
        moved = self.ctx().failed / "data"
        self.assertFalse((moved / "monitoring.on").exists())
        self.assertFalse((self.data / "monitoring.on").exists())

    def test_failed_upgrade_to_on_leaves_monitoring_off(self) -> None:
        self.fresh(None)
        self.w.fake.doctor = 1
        with self.assertRaises(StepFailedError):
            self.upgrade(True)
        self.assertTrue(any(c[1] == "bootstrap" for c in self.fake.calls))
        self.assert_no_monitoring()

    def test_failed_upgrade_to_off_puts_monitoring_back(self) -> None:
        self.fresh(True)
        (self.data / "alerts.json").write_bytes(ALERTS)
        job = self.plist.read_bytes()
        self.w.fake.doctor = 1
        with self.assertRaises(StepFailedError):
            self.upgrade(False)
        self.assertTrue(any(c[1] == "bootout" for c in self.fake.calls))
        self.assertTrue((self.data / "monitoring.on").exists())
        self.assertEqual((self.data / "alerts.json").read_bytes(), ALERTS)
        self.assertEqual(self.plist.read_bytes(), job)
        self.assertTrue(self.fake.loaded)


class UninstallTest(MonitoringCase):
    """Uninstall removes the job, the marker files and the folder."""

    def test_uninstall_removes_the_job_markers_and_folder(self) -> None:
        self.fresh(True)
        (self.data / "alerts.json").write_bytes(ALERTS)
        ctx = self.ctx()
        self.w.out.clear()
        self.assertTrue(un.uninstall(ctx))
        self.assertFalse(self.fake.loaded)
        self.assertFalse(self.plist.exists())
        self.assertFalse(self.folder.exists())
        moved = ctx.removed / "muninn"
        self.assertTrue(moved.is_dir())
        self.assertFalse((moved / "monitoring.on").exists())
        self.assertFalse((moved / "alerts.json").exists())
        self.assertIn("Homebrew", self.said())

    def test_purge_uninstall_removes_the_folder(self) -> None:
        self.fresh(True)
        self.assertTrue(un.uninstall(self.ctx(), True))
        self.assertFalse(self.folder.exists())
        self.assertFalse(self.data.exists())
        self.assertFalse(self.plist.exists())
        self.assertFalse(self.fake.loaded)

    def test_dry_run_uninstall_removes_nothing(self) -> None:
        self.fresh(True)
        self.assertTrue(un.uninstall(self.ctx(dry_run=True)))
        self.assertTrue(self.fake.loaded)
        self.assertTrue(self.plist.exists())
        self.assertTrue(self.folder.is_dir())
        self.assertTrue((self.data / "monitoring.on").exists())

    def test_uninstall_without_monitoring_makes_no_metrics_call(self) -> None:
        self.fresh(None)
        self.assertTrue(un.uninstall(self.ctx()))
        self.assertEqual(self.fake.calls, [])


if __name__ == "__main__":
    unittest.main()
