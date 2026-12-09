"""Check the shipped monitoring files and the wrapper flag."""

from __future__ import annotations

import configparser
import json
import re
import unittest
from typing import Any

from muninn.obs_metrics_names import METRICS
from tests.install_wrapper_support import WrapperFixture
from tests.installer_support import ROOT
from tests.monitoring_install_support import CONFIG_FILES, TEMPLATES

FOLDER = "@HOME@/.local/share/muninn-monitoring"
ROWS = ["health", "latency", "storage", "retrieval", "value", "safety"]
SUFFIX = re.compile(r"_(bucket|sum|count)\Z")
NAME = re.compile(r"\bmuninn_[a-z_]+")


def text(rel: str) -> str:
    """Read one monitoring template.

    Args:
        rel: The path below ``integrations/monitoring``.

    Returns:
        The text of the template.
    """
    return (ROOT / TEMPLATES / rel).read_text()


def dashboard() -> dict[str, Any]:
    """Return the parsed dashboard JSON."""
    board: dict[str, Any] = json.loads(text("dashboards/muninn.json"))
    return board


def panels(board: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten the panels of a dashboard and the panels of each row.

    Args:
        board: The parsed dashboard.

    Returns:
        The panels in order. A collapsed row comes before its panels.
    """
    out: list[dict[str, Any]] = []
    for panel in board["panels"]:
        out.append(panel)
        out.extend(panel.get("panels", []))
    return out


def queries(panel: dict[str, Any]) -> list[str]:
    """Return the ``expr`` of each target of a panel."""
    return [t["expr"] for t in panel.get("targets", []) if t.get("expr")]


class ConfigFileTest(unittest.TestCase):
    """The Prometheus and Grafana files listen on 127.0.0.1 only."""

    def test_folder_holds_the_six_files(self) -> None:
        root = ROOT / TEMPLATES
        found = sorted(
            path.relative_to(root).as_posix()
            for path in root.rglob("*")
            if path.is_file()
        )
        self.assertEqual(found, sorted(CONFIG_FILES))

    def test_prometheus_args_listen_on_loopback_and_keep_a_year(self) -> None:
        args = text("prometheus.args").splitlines()
        lines = [line.strip() for line in args]
        for flag in (
            "--web.listen-address=127.0.0.1:9090",
            "--storage.tsdb.retention.time=365d",
            "--storage.tsdb.retention.size=5GB",
            f"--config.file={FOLDER}/prometheus.yml",
        ):
            self.assertIn(flag, lines)

    def test_prometheus_scrapes_the_exporter_each_minute(self) -> None:
        scrape = text("prometheus.yml")
        self.assertRegex(scrape, r"job_name:")
        self.assertIn("127.0.0.1:9479", scrape)
        self.assertRegex(scrape, r"scrape_interval:\s*[\"']?60s")

    def test_grafana_uses_loopback_and_the_password_file(self) -> None:
        ini = configparser.ConfigParser(interpolation=None)
        ini.read_string(text("grafana.ini"))
        self.assertEqual(ini["server"]["http_addr"], "127.0.0.1")
        self.assertEqual(ini["server"]["http_port"], "3000")
        self.assertEqual(
            ini["security"]["admin_password"],
            f"$__file{{{FOLDER}/grafana-admin-password}}",
        )
        self.assertEqual(
            ini["paths"]["provisioning"], f"{FOLDER}/provisioning"
        )

    def test_provisioning_points_at_prometheus_and_the_board(self) -> None:
        source = text("provisioning/datasources/muninn.yaml")
        self.assertRegex(source, r"type:\s*[\"']?prometheus")
        self.assertRegex(source, r"url:\s*[\"']?http://127\.0\.0\.1:9090")
        boards = text("provisioning/dashboards/muninn.yaml")
        where = re.escape(f"{FOLDER}/dashboards")
        self.assertRegex(boards, rf"path:\s*[\"']?{where}")

    def test_no_file_names_the_store_or_all_interfaces(self) -> None:
        for rel in CONFIG_FILES:
            body = text(rel).lower()
            self.assertNotIn("sqlite", body, rel)
            self.assertNotIn("0.0.0.0", body, rel)


class DashboardTest(unittest.TestCase):
    """The dashboard has six rows and reads only known metrics."""

    def test_rows_are_in_order(self) -> None:
        rows = [p for p in panels(dashboard()) if p.get("type") == "row"]
        titles = [str(row.get("title", "")).strip().lower() for row in rows]
        self.assertEqual(titles, ROWS)

    def test_each_row_has_a_panel_with_a_query(self) -> None:
        counts: list[int] = []
        for panel in panels(dashboard()):
            if panel.get("type") == "row":
                counts.append(0)
                continue
            self.assertTrue(queries(panel), panel.get("title"))
            if counts:
                counts[-1] += 1
        self.assertEqual(len(counts), len(ROWS))
        self.assertNotIn(0, counts)

    def test_queries_use_only_known_metric_names(self) -> None:
        board = dashboard()
        names = set(NAME.findall(json.dumps(board["annotations"])))
        for panel in panels(board):
            for expr in queries(panel):
                names.update(NAME.findall(expr))
        self.assertTrue(names)
        unknown = {n for n in names if SUFFIX.sub("", n) not in METRICS}
        self.assertEqual(unknown, set())

    def test_installs_show_as_bands(self) -> None:
        notes = dashboard()["annotations"]["list"]
        bands = [
            note
            for note in notes
            if note.get("enable") is True
            and "muninn_install_active" in json.dumps(note)
        ]
        self.assertTrue(bands)


class WrapperFlagTest(WrapperFixture):
    """bin/muninn-install passes the flag to the installer."""

    def test_wrapper_passes_the_flag_on_a_fresh_install(self) -> None:
        r = self.run_wrapper("--monitoring", "on", input="")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--fresh", self.argv())
        self.assertIn("--monitoring on", self.argv())
        self.assertIn(f"--sha {self.sha}", self.argv())

    def test_wrapper_passes_the_flag_on_an_upgrade(self) -> None:
        self.installed("a" * 40)
        r = self.run_wrapper("--monitoring", "off", input="")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--upgrade", self.argv())
        self.assertIn("--monitoring off", self.argv())


if __name__ == "__main__":
    unittest.main()
