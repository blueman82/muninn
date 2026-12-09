"""Check the shipped monitoring files and the wrapper flag."""

from __future__ import annotations

import configparser
import json
import os
import re
import shlex
import subprocess
import unittest
from pathlib import Path
from typing import Any

from muninn.obs_metrics_names import METRICS
from tests.install_wrapper_support import WrapperFixture
from tests.installer_support import ROOT, git
from tests.monitoring_install_support import CONFIG_FILES, TEMPLATES

FOLDER = "@HOME@/.local/share/muninn-monitoring"
ROWS = ["health", "latency", "storage", "retrieval", "value", "safety"]
SUFFIX = re.compile(r"_(bucket|sum|count)\Z")
NAME = re.compile(r"\bmuninn_[a-z_]+")
INSTALLER = "-m install.installer"
VALUED = ("--repo", "--sha", "--monitoring")
FRESH = {"--repo", "--sha", "--fresh", "--dry-run", "--monitoring"}
UPGRADE = {"--repo", "--sha", "--upgrade", "--dry-run", "--monitoring"}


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


def calls(argv: str) -> list[list[str]]:
    """Return the arguments of each installer call that the stub logged."""
    return [
        line.split()[2:]
        for line in argv.splitlines()
        if line.startswith(INSTALLER)
    ]


def flags(words: list[str]) -> dict[str, str]:
    """Map each flag of one installer call to its value.

    Args:
        words: The arguments of the call, after the module name.

    Returns:
        Each flag with its value. A flag with no value maps to "".
    """
    out: dict[str, str] = {}
    rest = list(words)
    while rest:
        flag = rest.pop(0)
        out[flag] = rest.pop(0) if flag in VALUED and rest else ""
    return out


def tree(root: Path) -> list[str]:
    """List the paths below ``root``, outside the ``.git`` folder."""
    return sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if ".git" not in path.relative_to(root).parts
    )


def hooks_path(root: Path) -> str:
    """Return the ``core.hooksPath`` of a checkout, or "" with no value."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    result = subprocess.run(
        ["git", "-C", str(root), "config", "--get", "core.hooksPath"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    return result.stdout.strip()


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

    def installer_call(self) -> dict[str, str]:
        """Return the flags of the one installer call of the run."""
        found = calls(self.argv())
        self.assertEqual(len(found), 1, self.argv())
        return flags(found[0])

    def fake_brew(self) -> dict[str, str]:
        """Put a ``brew`` on PATH that makes a mark file when it runs.

        Returns:
            The PATH value for the wrapper, with the fake ``brew`` first.
        """
        folder = self.log.parent / "fakebin"
        folder.mkdir(exist_ok=True)
        brew = folder / "brew"
        mark = shlex.quote(str(folder / "ran"))
        brew.write_text(f"#!/bin/sh\ntouch {mark}\n")
        brew.chmod(0o755)
        return {"PATH": f"{folder}{os.pathsep}{os.environ['PATH']}"}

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

    def test_check_passes_the_flag_in_either_order(self) -> None:
        for args in (
            ("--check", "--monitoring", "on"),
            ("--monitoring", "on", "--check"),
        ):
            with self.subTest(args=args):
                self.log.unlink(missing_ok=True)
                root = self.hook_repo()
                head = git(root, "rev-parse", "HEAD").decode().strip()
                before = tree(root), tree(self.home)
                r = self.run_wrapper(
                    *args, script=root / "bin/muninn-install", input="y\ny\n"
                )
                self.assertEqual(r.returncode, 0, r.stderr)
                got = self.installer_call()
                self.assertEqual(set(got), FRESH)
                self.assertEqual(got["--monitoring"], "on")
                self.assertEqual(got["--sha"], head)
                self.assertIn(f"Fresh install of {head[:7]}", r.stdout)
                self.assertIn("OK to run", r.stdout)
                self.assertNotIn("[y/N]", r.stderr)
                self.assertEqual((tree(root), tree(self.home)), before)
                self.assertEqual(hooks_path(root), "")

    def test_dry_run_after_the_flag_gives_the_preview(self) -> None:
        self.installed("a" * 40)
        r = self.run_wrapper("--monitoring", "off", "--dry-run", input="")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.installer_call()
        self.assertEqual(set(got), UPGRADE)
        self.assertEqual(got["--monitoring"], "off")
        self.assertIn(f"Upgrade: aaaaaaa -> {self.sha[:7]}", r.stdout)
        self.assertIn("OK to run", r.stdout)

    def test_check_passes_no_other_argument(self) -> None:
        self.installed("a" * 40)
        other = str(self.home / "elsewhere")
        r = self.run_wrapper(
            "--check", "--monitoring", "off", "--home", other, input=""
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.installer_call()
        self.assertEqual(set(got), UPGRADE)
        self.assertEqual(got["--monitoring"], "off")
        self.assertNotIn(other, self.argv())

    def test_check_passes_the_value_as_given(self) -> None:
        r = self.run_wrapper("--check", "--monitoring", "maybe", input="")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.installer_call()["--monitoring"], "maybe")

    def test_check_with_no_value_stops_before_the_installer(self) -> None:
        r = self.run_wrapper("--check", "--monitoring", input="")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.argv(), "")
        self.assertIn("--monitoring", r.stderr)

    def test_check_with_no_flag_keeps_its_call(self) -> None:
        r = self.run_wrapper("--check", input="")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.installer_call()
        self.assertEqual(set(got), FRESH - {"--monitoring"})

    def test_dry_run_first_gives_the_preview(self) -> None:
        brew_env = self.fake_brew()
        cases: list[tuple[str, ...]] = [
            ("--dry-run",),
            ("--dry-run", "--monitoring", "on"),
            ("--dry-run", "--monitoring", "off"),
        ]
        for args in cases:
            with self.subTest(args=args):
                self.log.unlink(missing_ok=True)
                root = self.hook_repo()
                head = git(root, "rev-parse", "HEAD").decode().strip()
                before = tree(root), tree(self.home)
                r = self.run_wrapper(
                    *args,
                    script=root / "bin/muninn-install",
                    input="y\ny\n",
                    extra_env=brew_env,
                )
                self.assertEqual(r.returncode, 0, r.stderr)
                got = self.installer_call()
                if len(args) > 1:
                    self.assertEqual(set(got), FRESH)
                    self.assertEqual(got["--monitoring"], args[2])
                else:
                    self.assertEqual(set(got), FRESH - {"--monitoring"})
                self.assertEqual(got["--sha"], head)
                repo = Path(got["--repo"]).resolve()
                self.assertEqual(repo, root.resolve())
                self.assertIn(f"Fresh install of {head[:7]}", r.stdout)
                self.assertIn("OK to run", r.stdout)
                self.assertNotIn("[y/N]", r.stderr)
                self.assertEqual((tree(root), tree(self.home)), before)
                self.assertEqual(hooks_path(root), "")
                ran = self.log.parent / "fakebin" / "ran"
                self.assertFalse(ran.exists())

    def test_dry_run_matches_check_in_each_order(self) -> None:
        self.installed("a" * 40)
        tails: list[tuple[str, ...]] = [
            (),
            ("--monitoring", "on"),
            ("--monitoring", "off"),
        ]
        for tail in tails:
            self.log.unlink(missing_ok=True)
            check = self.run_wrapper("--check", *tail, input="")
            self.assertEqual(check.returncode, 0, check.stderr)
            want = self.argv()
            self.assertTrue(want)
            for args in (("--dry-run", *tail), (*tail, "--dry-run")):
                with self.subTest(args=args):
                    self.log.unlink(missing_ok=True)
                    r = self.run_wrapper(*args, input="")
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertEqual(self.argv(), want)
                    self.assertEqual(r.stdout, check.stdout)

    def test_dry_run_first_passes_no_other_argument(self) -> None:
        self.installed("a" * 40)
        other = str(self.home / "elsewhere")
        r = self.run_wrapper(
            "--dry-run",
            "--fresh",
            "--monitoring",
            "on",
            "--home",
            other,
            input="",
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.installer_call()
        self.assertEqual(set(got), UPGRADE)
        self.assertEqual(got["--monitoring"], "on")
        self.assertNotIn(other, self.argv())
        self.assertIn("OK to run", r.stdout)

    def test_dry_run_first_with_no_value_stops(self) -> None:
        r = self.run_wrapper("--dry-run", "--monitoring", input="")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.argv(), "")
        self.assertIn("--monitoring", r.stderr)

    def test_dry_run_first_stops_on_a_half_install(self) -> None:
        self.data.mkdir(parents=True)
        r = self.run_wrapper("--dry-run", input="")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.argv(), "")
        self.assertIn("half-installed", r.stderr)

    def test_dry_run_with_repo_and_sha_goes_to_the_installer(self) -> None:
        other = str(self.home / "elsewhere")
        args = (
            "--dry-run",
            "--repo",
            str(ROOT),
            "--sha",
            self.sha,
            "--fresh",
            "--home",
            other,
        )
        r = self.run_wrapper(*args, input="")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(calls(self.argv()), [list(args)])
        self.assertNotIn("OK to run", r.stdout)


if __name__ == "__main__":
    unittest.main()
