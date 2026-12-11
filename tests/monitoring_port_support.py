"""Helpers for the tests of the note for a monitoring port in use."""

from __future__ import annotations

import json
import socket
import threading
import unittest

from tests.monitoring_install_support import MonitoringCase
from tests.monitoring_signal_fakes import CONFIG_PATH

ARGS = "prometheus.args"
INI = "grafana.ini"
SOURCE = "provisioning/datasources/muninn.yaml"
NAMES = {ARGS: "Prometheus", INI: "Grafana"}
DOCKER = "com.docker.backend"
BODY_LIMIT = 1048576
JOB = (
    "- job_name: {}\n"
    "  static_configs:\n"
    "  - targets:\n"
    "    - 127.0.0.1:9479\n"
)
HEAD = (
    "HTTP/1.1 {} X\r\n"
    "Content-Type: application/json\r\n"
    "Content-Length: {}\r\n"
    "Connection: close\r\n\r\n"
)


def args_text(port: object) -> str:
    """Return a ``prometheus.args`` text with one listen port."""
    return f"--web.listen-address=127.0.0.1:{port}\n"


def ini_text(port: object) -> str:
    """Return a ``grafana.ini`` text with one HTTP port."""
    return f"[server]\nhttp_port = {port}\n"


def config(*jobs: str) -> tuple[int, bytes]:
    """Return the config answer of a Prometheus with the given jobs.

    Args:
        *jobs: The name of each scrape job.

    Returns:
        The status 200 and the JSON body.
    """
    start = "global:\n  scrape_interval: 1m\nscrape_configs:\n"
    text = start + "".join(JOB.format(job) for job in jobs)
    answer = {"status": "success", "data": {"yaml": text}}
    return 200, json.dumps(answer).encode()


def padded(size: int) -> tuple[int, bytes]:
    """Return a config answer of the Muninn job with an exact size.

    Args:
        size: The number of bytes of the JSON body.

    Returns:
        The status 200 and the JSON body with a long key ``pad``.
    """
    head = config("muninn")[1][:-1] + b', "pad": "'
    tail = b'"}'
    fill = size - len(head) - len(tail)
    return 200, head + b"x" * fill + tail


class PortCase(MonitoringCase):
    """Helpers for the port note."""

    def notes(self) -> list[str]:
        """Return the printed lines about a port in use."""
        return [line for line in self.w.out if " is in use" in line]

    def assert_notes(self, **ports: int) -> None:
        """Assert one first note for each given port, and no other line.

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

    def first(self, rel: str, port: int) -> str:
        """Return the first note, for a holder that nobody knows.

        Args:
            rel: The config file below the monitoring folder.
            port: The port in use.

        Returns:
            The full line.
        """
        return (
            f"Port {port} is in use; if this is not the Muninn {NAMES[rel]},"
            f" change the port in {self.folder / rel}"
        )

    def line(self, rel: str, port: int, app: str | None = None) -> str:
        """Return the line for a port that a different application holds.

        Args:
            rel: The config file below the monitoring folder.
            port: The port in use.
            app: The name of the application. None means no known name.

        Returns:
            The full line.
        """
        holder = f" by {app}" if app else ""
        return (
            f"Port {port} is in use{holder}, not by Muninn."
            f" Change the port in {self.folder / rel}"
        )

    def assert_lines(self, *lines: str) -> None:
        """Assert that the port lines are the given lines and no other.

        Args:
            *lines: Each full line that the installer must print.
        """
        self.assertEqual(sorted(self.notes()), sorted(lines))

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


class LocalServer:
    """A test listener on 127.0.0.1 that answers the config call."""

    def __init__(self, tc: unittest.TestCase, body: bytes | None) -> None:
        """Listen on a free port and answer on a thread.

        Args:
            tc: The test that owns the listener.
            body: The body of the config answer. None gives no answer.
        """
        self.body = body
        self.requests: list[bytes] = []
        self.stop = threading.Event()
        self.server = socket.create_server(("127.0.0.1", 0))
        self.server.settimeout(0.1)
        self.port: int = self.server.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()
        tc.addCleanup(self.close)

    def serve(self) -> None:
        """Answer each connection until the test ends."""
        while not self.stop.is_set():
            try:
                conn, _ = self.server.accept()
            except OSError:
                continue
            with conn:
                try:
                    self.answer(conn)
                except OSError:
                    continue

    def answer(self, conn: socket.socket) -> None:
        """Read one request and send the answer, if there is one.

        Args:
            conn: The connection of one client.
        """
        conn.settimeout(2)
        data = b""
        while b"\r\n\r\n" not in data:
            part = conn.recv(4096)
            if not part:
                return
            data += part
        self.requests.append(data)
        if self.body is None:
            # A silent server makes the client wait for its timeout.
            self.stop.wait(3)
            return
        good = data.startswith(f"GET {CONFIG_PATH} ".encode())
        body = self.body if good else b"not found"
        head = HEAD.format(200 if good else 404, len(body))
        conn.sendall(head.encode() + body)

    def close(self) -> None:
        """Stop the thread and close the listener."""
        self.stop.set()
        self.thread.join(5)
        self.server.close()
