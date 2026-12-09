"""``muninn metrics serve``: loopback only, GET /metrics only, no call log.

The tests use a free port of 127.0.0.1, a temp ``MUNINN_HOME`` and a temp
``HOME``. No test installs a service or reads a real store.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import plistlib
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest import mock

from muninn import obs_metrics, obs_metrics_http, store
from muninn.cli_parser import build_parser
from tests.monitoring_support import value

ROOT = Path(__file__).resolve().parents[1]
PLIST = ROOT / "launchd/com.muninn.metrics.plist"
POLLER_PLIST = ROOT / "launchd/com.muninn.plist"
HOSTS = ("0.0.0.0", "::", "::1", "192.168.1.5", "localhost", "127.0.0.2")


def free_port() -> int:
    """Ask the system for a free port on 127.0.0.1.

    Returns:
        A port that no socket holds at this moment.
    """
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def fetch(url: str, method: str = "GET") -> tuple[int, str, str]:
    """Send one request and read the answer.

    Args:
        url: The full address of the request.
        method: The HTTP method of the request.

    Returns:
        The status code, the body text and the content type.
    """
    request = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            kind = answer.headers.get("Content-Type", "")
            return answer.status, answer.read().decode("utf-8"), kind
    except urllib.error.HTTPError as error:
        kind = error.headers.get("Content-Type", "")
        return error.code, error.read().decode("utf-8"), kind


def ended(child: subprocess.Popen[bytes]) -> str:
    """Read the exit code and the stderr of a child that ended.

    Args:
        child: The child process. It ended or the caller killed it.

    Returns:
        A short text with the exit code and the stderr of the child.
    """
    _, err = child.communicate(timeout=30)
    text = (err or b"").decode("utf-8", "replace")
    return f"exit {child.returncode}, stderr: {text!r}"


def wait_for(url: str, child: subprocess.Popen[bytes]) -> tuple[int, str, str]:
    """Fetch a page again and again until the server answers.

    The wait stops at once when the child ends before it answers.

    Args:
        url: The full address of the page.
        child: The child process that serves the page.

    Returns:
        The status code, the body text and the content type.

    Raises:
        AssertionError: If the child ends before it answers. The text
            holds the exit code and the stderr of the child.
        TimeoutError: If the server gives no answer in 30 seconds. The
            text holds the stderr of the killed child.
    """
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if child.poll() is not None:
            raise AssertionError(f"{url}: child ended, {ended(child)}")
        try:
            return fetch(url)
        except OSError:
            time.sleep(0.1)
    child.kill()
    raise TimeoutError(f"{url}: no answer, {ended(child)}")


def stop(child: subprocess.Popen[bytes]) -> None:
    """End a child process that a test started, if it still runs.

    Args:
        child: The child process.
    """
    if child.poll() is None:
        child.kill()
    child.wait(timeout=30)


def load(path: Path) -> dict[str, Any]:
    """Parse one launchd plist.

    Args:
        path: The plist file.

    Returns:
        The top dict of the plist.
    """
    with path.open("rb") as handle:
        return plistlib.load(handle)


class ServerCase(unittest.TestCase):
    """Give each test an exporter in a temp data dir."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.home = root / "data"
        self.home.mkdir(mode=0o700)
        lib = root / "lib"
        lib.mkdir(mode=0o700)
        self.stats_runs = 0
        self.exporter = obs_metrics.Exporter(
            self.home,
            lib,
            stats_runner=self.run_stats,
            now=time.time(),
        )

    def run_stats(self) -> dict[str, object] | None:
        """Count one stats run.

        Returns:
            An empty stats answer.
        """
        self.stats_runs += 1
        return {}

    def start(self) -> str:
        """Start a server on a free loopback port in a thread.

        Returns:
            The address of the server, with no path.
        """
        server = obs_metrics_http.make_server(self.exporter, "127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.assertEqual(server.server_address[0], "127.0.0.1")
        return f"http://127.0.0.1:{server.server_port}"


class ServerTests(ServerCase):
    """The server answers GET /metrics from memory and nothing else."""

    def test_metrics_page_answers(self) -> None:
        self.exporter.collect(time.time())
        status, body, kind = fetch(self.start() + "/metrics")
        self.assertEqual(status, 200)
        self.assertTrue(kind.startswith("text/plain"), kind)
        self.assertIn("muninn_exporter_up 1", body.splitlines())

    def test_other_paths_get_404(self) -> None:
        base = self.start()
        for path in ("/", "/metricsx", "/metrics/x", "/alerts.json"):
            status, body, _ = fetch(base + path)
            self.assertEqual(status, 404, path)
            self.assertNotIn("muninn_", body)

    def test_other_methods_get_405(self) -> None:
        url = self.start() + "/metrics"
        for method in ("POST", "PUT", "DELETE"):
            status, body, _ = fetch(url, method)
            self.assertEqual(status, 405, method)
            self.assertNotIn("muninn_", body)

    def test_server_writes_no_access_log(self) -> None:
        base = self.start()
        sink = io.StringIO()
        with contextlib.redirect_stderr(sink):
            self.assertEqual(fetch(base + "/metrics")[0], 200)
            self.assertEqual(fetch(base + "/x")[0], 404)
            self.assertEqual(fetch(base + "/metrics", "POST")[0], 405)
        self.assertEqual(sink.getvalue(), "")

    def test_server_refuses_other_hosts(self) -> None:
        for host in (*HOSTS, ""):
            with self.assertRaises(ValueError, msg=host):
                obs_metrics_http.make_server(self.exporter, host, 0)

    def test_server_makes_no_name_lookup(self) -> None:
        names = ("getfqdn", "gethostbyaddr", "gethostbyname")
        with contextlib.ExitStack() as stack:
            lookups = [
                stack.enter_context(
                    mock.patch.object(
                        socket, name, side_effect=AssertionError(name)
                    )
                )
                for name in names
            ]
            server = obs_metrics_http.make_server(
                self.exporter, "127.0.0.1", 0
            )
        self.addCleanup(server.server_close)
        for lookup in lookups:
            lookup.assert_not_called()
        self.assertEqual(server.server_address[0], "127.0.0.1")
        self.assertEqual(server.server_name, "127.0.0.1")
        self.assertEqual(server.server_port, server.server_address[1])

    def test_thousand_scrapes_read_no_store_and_log_nothing(self) -> None:
        self.exporter.collect(time.time())
        url = self.start() + "/metrics"
        ro = mock.patch.object(store, "connect_ro", wraps=store.connect_ro)
        raw = mock.patch.object(sqlite3, "connect", wraps=sqlite3.connect)
        with ro as reader, raw as opener:
            codes = {fetch(url)[0] for _ in range(1000)}
        self.assertEqual(codes, {200})
        reader.assert_not_called()
        opener.assert_not_called()
        self.assertEqual(self.stats_runs, 0)
        self.assertFalse((self.home / "calls.jsonl").exists())


class CommandTests(unittest.TestCase):
    """The command refuses public addresses and serves on loopback."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.home = root / "data"
        self.home.mkdir(mode=0o700)
        self.env = {
            **os.environ,
            "HOME": str(root),
            "MUNINN_HOME": str(self.home),
        }
        self.env.pop("MUNINN_NO_CALLLOG", None)

    def command(self, *args: str) -> list[str]:
        """Build the command line of one muninn call.

        Args:
            *args: The arguments after the program name.

        Returns:
            The program and its arguments.
        """
        return [sys.executable, "-B", "-m", "muninn", *args]

    def run_muninn(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Run one muninn call that must end by itself.

        Args:
            *args: The arguments after the program name.

        Returns:
            The finished process with its text output.
        """
        return subprocess.run(
            self.command(*args),
            cwd=ROOT,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_defaults_are_loopback_and_9479(self) -> None:
        args = build_parser().parse_args(["metrics", "serve"])
        self.assertEqual(args.host, "127.0.0.1")
        self.assertEqual(args.port, 9479)

    def test_public_hosts_are_refused(self) -> None:
        port = str(free_port())
        for host in HOSTS:
            done = self.run_muninn(
                "metrics",
                "serve",
                "--host",
                host,
                "--port",
                port,
            )
            self.assertEqual(done.returncode, 2, host)
            self.assertEqual(json.loads(done.stdout)["error"], "refused")

    def test_bad_ports_are_refused(self) -> None:
        for port in ("0", "70000", "-1"):
            done = self.run_muninn("metrics", "serve", "--port", port)
            self.assertEqual(done.returncode, 2, port)

    def test_busy_port_exits_3(self) -> None:
        with socket.socket() as holder:
            holder.bind(("127.0.0.1", 0))
            holder.listen()
            port = str(holder.getsockname()[1])
            done = self.run_muninn("metrics", "serve", "--port", port)
        self.assertEqual(done.returncode, 3)
        self.assertEqual(json.loads(done.stdout)["error"], "busy")

    def serve_until(self, sig: signal.Signals) -> None:
        """Serve on a free port, then stop the command with a signal.

        Args:
            sig: The signal that stops the command.
        """
        port = free_port()
        child = subprocess.Popen(
            self.command("metrics", "serve", "--port", str(port)),
            cwd=ROOT,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(stop, child)
        base = f"http://127.0.0.1:{port}"
        status, body, _ = wait_for(base + "/metrics", child)
        self.assertEqual(status, 200)
        self.assertIn("muninn_exporter_up 1", body.splitlines())
        self.assertEqual(fetch(base + "/x")[0], 404)
        alerts = self.home / "alerts.json"
        self.assertEqual(stat.S_IMODE(alerts.stat().st_mode), 0o600)
        child.send_signal(sig)
        out, err = child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0)
        self.assertEqual(out, b"")
        self.assertEqual(err, b"")
        self.assertFalse((self.home / "calls.jsonl").exists())

    def test_port_flag_serves_until_term(self) -> None:
        self.serve_until(signal.SIGTERM)

    def test_port_flag_serves_until_int(self) -> None:
        self.serve_until(signal.SIGINT)

    def served_page(self) -> str:
        """Serve on a free port, read one page, then stop the command.

        Returns:
            The metrics page of the first scrape.
        """
        port = free_port()
        child = subprocess.Popen(
            self.command("metrics", "serve", "--port", str(port)),
            cwd=ROOT,
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(stop, child)
        url = f"http://127.0.0.1:{port}/metrics"
        status, body, _ = wait_for(url, child)
        self.assertEqual(status, 200)
        child.send_signal(signal.SIGTERM)
        child.communicate(timeout=30)
        return body

    def test_command_reads_install_log_under_home(self) -> None:
        lib = Path(self.env["HOME"]) / ".local/lib/muninn"
        lib.mkdir(parents=True)
        at = time.time()
        line = {"event": "install_progress", "at": at}
        (lib / "install.log").write_text(json.dumps(line) + "\n")
        body = self.served_page()
        self.assertEqual(value(body, "muninn_install_active"), 1)
        last = value(body, "muninn_install_last_timestamp_seconds")
        self.assertAlmostEqual(last or 0.0, at, delta=2)

    def test_command_runs_stats_in_a_child(self) -> None:
        store.connect_rw(store.db_path(self.home)).close()
        beat = {
            "last_pass_at": time.time() - 5,
            "alive_at": None,
            "interval_s": 60.0,
            "pid": os.getpid(),
            "failed": 0,
        }
        (self.home / "status.json").write_text(json.dumps(beat))
        body = self.served_page()
        self.assertIsNotNone(value(body, "muninn_stats_run_seconds"))
        found = value(body, "muninn_stats_hash_mismatches")
        self.assertEqual(found, 0)
        self.assertFalse((self.home / "calls.jsonl").exists())


class PlistTests(unittest.TestCase):
    """The metrics job copies the poller job and runs the exporter."""

    def test_metrics_plist_copies_the_poller_plist(self) -> None:
        job = load(PLIST)
        poller = load(POLLER_PLIST)
        self.assertEqual(job["Label"], "com.muninn.metrics")
        self.assertEqual(
            job["ProgramArguments"],
            [
                "@HOME@/.local/lib/muninn/current/bin/muninn",
                "metrics",
                "serve",
            ],
        )
        self.assertEqual(set(job), set(poller))
        for key in set(poller) - {"Label", "ProgramArguments"}:
            self.assertEqual(job[key], poller[key], key)


if __name__ == "__main__":
    unittest.main()
