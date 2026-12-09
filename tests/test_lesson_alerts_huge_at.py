"""An alert time that no float can hold counts as a broken file."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from muninn import obs_alerts

HUGE = "9" * 400


class HugeAtTests(unittest.TestCase):
    """The hooks and doctor read a huge ``at`` and raise nothing."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        (self.home / obs_alerts.MONITORING_ON).write_text("")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write(self, at: str) -> None:
        """Write an ``alerts.json`` with a raw ``at`` number.

        Args:
            at: The JSON text of the ``at`` value.
        """
        body = '{"at": ' + at + ', "alerts": ["poller_stale"]}'
        path = self.home / obs_alerts.ALERTS
        path.write_text(body)
        path.chmod(0o600)

    def test_a_huge_at_gives_no_codes(self) -> None:
        for at in (HUGE, "-" + HUGE):
            with self.subTest(at=at[:3]):
                self.write(at)
                self.assertEqual(obs_alerts.alert_codes(self.home), ())

    def test_doctor_reports_a_huge_at_as_unreadable(self) -> None:
        for at in (HUGE, "-" + HUGE):
            with self.subTest(at=at[:3]):
                self.write(at)
                check = obs_alerts.monitor_alerts_check(self.home)
                self.assertEqual(check[1:3], (None, "alerts_unreadable"))


if __name__ == "__main__":
    unittest.main()
