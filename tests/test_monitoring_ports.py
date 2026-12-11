"""Rehearse the note for a Prometheus or Grafana port that is in use."""

from __future__ import annotations

import shutil
import socket
import unittest
from unittest import mock

from tests.monitoring_install_support import (
    REAL_CONNECT,
    MonitoringCase,
    rendered,
)

ARGS = "prometheus.args"
INI = "grafana.ini"
SOURCE = "provisioning/datasources/muninn.yaml"
NAMES = {ARGS: "Prometheus", INI: "Grafana"}


def args_text(port: object) -> str:
    """Return a ``prometheus.args`` text with one listen port."""
    return f"--web.listen-address=127.0.0.1:{port}\n"


def ini_text(port: object) -> str:
    """Return a ``grafana.ini`` text with one HTTP port."""
    return f"[server]\nhttp_port = {port}\n"


class PortCase(MonitoringCase):
    """Helpers for the port note."""

    def notes(self) -> list[str]:
        """Return the printed lines that hold a port note."""
        return [line for line in self.w.out if "in use;" in line]

    def assert_notes(self, **ports: int) -> None:
        """Assert one note for each given port, and no other note.

        Args:
            **ports: ``prometheus`` or ``grafana`` with its port number.
        """
        found = self.notes()
        self.assertEqual(len(found), len(ports), found)
        for rel, name in NAMES.items():
            port = ports.get(name.lower())
            if port is None:
                continue
            words = (
                f"in use; if this is not the Muninn {name},"
                f" change the port in {self.folder / rel}"
            )
            lines = [line for line in found if words in line]
            self.assertEqual(len(lines), 1, found)
            self.assertNotIn("\n", lines[0])
            self.assertRegex(lines[0].split("in use;")[0], rf"\b{port}\b")

    def write(self, rel: str, data: str | bytes) -> None:
        """Write one config file of the monitoring folder.

        Args:
            rel: The path below the monitoring folder.
            data: The content of the file.
        """
        path = self.folder / rel
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_bytes(data.encode() if isinstance(data, str) else data)

    def move_ports(self) -> dict[str, bytes]:
        """Move the installed files to the ports 9091 and 3001.

        Returns:
            The bytes of the three changed files.
        """
        changes = (
            (ARGS, ":9090", ":9091"),
            (INI, "= 3000", "= 3001"),
            (SOURCE, ":9090", ":9091"),
        )
        for rel, old, new in changes:
            path = self.folder / rel
            text = path.read_text()
            self.assertIn(old, text)
            path.write_text(text.replace(old, new))
        return self.kept()

    def kept(self) -> dict[str, bytes]:
        """Return the bytes of the three files that name a port."""
        names = (ARGS, INI, SOURCE)
        return {rel: (self.folder / rel).read_bytes() for rel in names}

    def preview(self) -> int:
        """Run the preview of a first install with monitoring on."""
        ctx = self.ctx(fresh=True, dry_run=True, monitoring=True)
        return self.run_entry(ctx, None)[0]


class InstallTest(PortCase):
    """An install tells the person about a port that answers."""

    def test_busy_ports_give_one_line_each_and_no_error(self) -> None:
        self.connect.busy = {9090, 3000}
        ctx = self.ctx(fresh=True, monitoring=True)
        refuse = AssertionError("the installer opened a listener")
        with (
            mock.patch.object(socket.socket, "bind", side_effect=refuse),
            mock.patch.object(socket.socket, "listen", side_effect=refuse),
        ):
            code, _ = self.run_entry(ctx, None)
        self.assertEqual(code, 0)
        self.assertTrue(self.fake.loaded)
        self.assert_notes(prometheus=9090, grafana=3000)

    def test_only_the_busy_port_gets_a_line(self) -> None:
        for name, port in (("prometheus", 9090), ("grafana", 3000)):
            with self.subTest(name=name):
                self.connect.busy = {port}
                self.w.out.clear()
                self.assertEqual(self.preview(), 0)
                self.assert_notes(**{name: port})

    def test_free_ports_give_no_line(self) -> None:
        errors = (
            ConnectionRefusedError,
            TimeoutError,
            PermissionError,
            OSError,
        )
        for error in errors:
            with self.subTest(error=error.__name__):
                self.connect.error = error
                self.connect.calls.clear()
                self.w.out.clear()
                self.assertEqual(self.preview(), 0)
                self.assert_notes()
                self.assertEqual(self.connect.ports(), {9090, 3000})
                for address, timeout in self.connect.calls:
                    self.assertEqual(address[0], "127.0.0.1")
                    self.assertIsInstance(timeout, (int, float))
                    self.assertGreater(timeout, 0)
                    self.assertLessEqual(timeout, 1)

    def test_upgrade_reads_the_ports_of_the_kept_files(self) -> None:
        self.fresh(True)
        before = self.move_ports()
        self.connect.busy = {9090, 3000, 9091, 3001}
        self.connect.calls.clear()
        self.w.out.clear()
        sha = self.commit("v2")
        code, _ = self.run_entry(self.ctx(upgrade=True), None, sha=sha)
        self.assertEqual(code, 0)
        self.assert_notes(prometheus=9091, grafana=3001)
        self.assertEqual(self.connect.ports(), {9091, 3001})
        self.assertEqual(self.kept(), before)


class PreviewTest(PortCase):
    """``--check`` and ``--dry-run`` give the note and write nothing."""

    def test_first_install_preview_reads_the_templates(self) -> None:
        self.connect.busy = {9090, 3000}
        self.assertEqual(self.preview(), 0)
        self.assert_notes(prometheus=9090, grafana=3000)
        self.assertFalse(self.folder.exists())
        self.assertFalse(self.data.exists())
        self.assertEqual(self.fake.mutations(), [])
        self.assertEqual(self.fake.brew, [])

    def test_upgrade_preview_reads_the_kept_files(self) -> None:
        self.fresh(True)
        before = self.move_ports()
        found = sorted(self.folder.rglob("*"))
        self.connect.busy = {9091, 3001}
        self.w.out.clear()
        sha = self.commit("v2")
        ctx = self.ctx(upgrade=True, dry_run=True)
        code, _ = self.run_entry(ctx, None, sha=sha)
        self.assertEqual(code, 0)
        self.assert_notes(prometheus=9091, grafana=3001)
        self.assertEqual(self.kept(), before)
        self.assertEqual(sorted(self.folder.rglob("*")), found)

    def test_a_missing_file_uses_its_template(self) -> None:
        self.write(ARGS, args_text(9091))
        self.connect.busy = {9091, 3000}
        self.assertEqual(self.preview(), 0)
        self.assert_notes(prometheus=9091, grafana=3000)
        self.assertFalse((self.folder / INI).exists())

    def test_guard_monitoring_off_looks_at_no_port(self) -> None:
        self.connect.busy = {9090, 3000}
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                ctx = self.ctx(fresh=True, dry_run=dry_run, monitoring=False)
                self.assertEqual(self.run_entry(ctx, None)[0], 0)
                self.assertEqual(self.connect.calls, [])
                self.assert_notes()


class FileTest(PortCase):
    """Only a valid port of a config file gets a connect."""

    def test_prometheus_file_with_no_port_is_skipped(self) -> None:
        bad: tuple[str | bytes, ...] = (
            "",
            "--storage.tsdb.retention.time=365d\n",
            "# --web.listen-address=127.0.0.1:9090\n",
            "--web.listen-address=127.0.0.1\n",
            args_text("abc"),
            args_text(0),
            args_text(70000),
            b"\xff\xfe\n",
        )
        self.write(INI, ini_text(3001))
        for data in bad:
            with self.subTest(data=data):
                self.write(ARGS, data)
                self.connect.busy = {9090, 3001}
                self.connect.calls.clear()
                self.w.out.clear()
                self.assertEqual(self.preview(), 0)
                self.assert_notes(grafana=3001)
                self.assertEqual(self.connect.ports(), {3001})

    def test_grafana_file_with_no_port_is_skipped(self) -> None:
        bad: tuple[str | bytes, ...] = (
            "",
            "[server]\n;http_port = 3000\n# http_port = 3000\n",
            "[other]\nhttp_port = 3000\n",
            "http_port = 3000\n",
            ini_text("abc"),
            ini_text(0),
            ini_text(70000),
            b"\xff\xfe\n",
        )
        self.write(ARGS, args_text(9091))
        for data in bad:
            with self.subTest(data=data):
                self.write(INI, data)
                self.connect.busy = {9091, 3000}
                self.connect.calls.clear()
                self.w.out.clear()
                self.assertEqual(self.preview(), 0)
                self.assert_notes(prometheus=9091)
                self.assertEqual(self.connect.ports(), {9091})

    def test_grafana_port_comes_from_the_server_part(self) -> None:
        other = "[database]\nhttp_port = 5000\n"
        server = "[server]\n;http_port = 3000\nhttp_port = 3001\n"
        secret = "[security]\nadmin_password = $__file{/x}\n"
        self.write(ARGS, args_text(9091))
        self.write(INI, other + server + secret)
        self.assertEqual(self.preview(), 0)
        self.assertEqual(self.connect.ports(), {9091, 3001})

    def test_a_key_before_the_first_part_keeps_the_note(self) -> None:
        self.write(ARGS, args_text(9091))
        self.write(INI, "app_mode = production\n" + ini_text(3001))
        self.connect.busy = {3001}
        self.assertEqual(self.preview(), 0)
        self.assert_notes(grafana=3001)

    def test_a_comment_after_the_grafana_port_keeps_the_note(self) -> None:
        self.write(ARGS, args_text(9091))
        for mark in (";", "#"):
            with self.subTest(mark=mark):
                self.write(INI, ini_text(f"3001 {mark} moved"))
                self.connect.busy = {3001}
                self.w.out.clear()
                self.assertEqual(self.preview(), 0)
                self.assert_notes(grafana=3001)

    def test_a_file_that_cannot_be_read_is_skipped(self) -> None:
        cases = (
            (ARGS, INI, ini_text(3001), "grafana", 3001),
            (INI, ARGS, args_text(9091), "prometheus", 9091),
        )
        for bad, good, text, name, port in cases:
            with self.subTest(bad=bad):
                shutil.rmtree(self.folder, ignore_errors=True)
                (self.folder / bad).mkdir(parents=True)
                self.write(good, text)
                self.connect.busy = {9090, 3000, port}
                self.connect.calls.clear()
                self.w.out.clear()
                self.assertEqual(self.preview(), 0)
                self.assert_notes(**{name: port})
                self.assertEqual(self.connect.ports(), {port})


class ListenerTest(PortCase):
    """The real connect finds a test listener on 127.0.0.1."""

    def test_a_real_listener_gives_the_lines(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            self.write(ARGS, args_text(port))
            self.write(INI, ini_text(port))
            with mock.patch("socket.create_connection", REAL_CONNECT):
                self.assertEqual(self.preview(), 0)
        self.assert_notes(prometheus=port, grafana=port)

    def test_guard_templates_name_the_default_ports(self) -> None:
        self.assertIn(b":9090\n", rendered(self.home, ARGS))
        self.assertIn(b"http_port = 3000\n", rendered(self.home, INI))


if __name__ == "__main__":
    unittest.main()
