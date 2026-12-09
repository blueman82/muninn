"""``muninn metrics serve``: the exporter page on 127.0.0.1 only.

The server answers ``GET /metrics`` from memory and nothing else. It writes
no access log, takes no lock of the store and adds no call log line.
"""

from __future__ import annotations

import errno
import json
import signal
import socketserver
import threading
import time
from argparse import Namespace
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import FrameType
from typing import cast

from muninn.cli_core import Env, Record, Result
from muninn.obs_metrics import Exporter, run_stats
from muninn.obs_metrics_names import LOOPBACK

__all__ = ["make_server", "serve_command"]

PATH = "/metrics"
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
COLLECT_EVERY_S = 15.0
# The loop reads the stop flag this often. A signal only sets it.
TICK_S = 0.2
MAX_PORT = 65535


class _Server(HTTPServer):
    """An HTTP server that holds the exporter of its page."""

    def __init__(self, exporter: Exporter, port: int) -> None:
        """Bind to the loopback address and listen.

        Args:
            exporter: The exporter that gives the page.
            port: The port. 0 lets the system choose one.
        """
        self.exporter = exporter
        super().__init__((LOOPBACK, port), _Handler)

    def server_bind(self) -> None:
        """Bind the socket and note the name without a name lookup.

        The base class calls ``socket.getfqdn``. On some hosts, that
        reverse lookup of 127.0.0.1 takes more than 30 s. The server
        listens only after it.
        """
        socketserver.TCPServer.server_bind(self)
        self.server_name = LOOPBACK
        self.server_port = int(self.server_address[1])


class _Handler(BaseHTTPRequestHandler):
    """Answer GET /metrics. Give 404 or 405 to each other request."""

    def _send(self, code: int, body: bytes) -> None:
        """Send one complete answer.

        Args:
            code: The HTTP status.
            body: The body bytes.
        """
        self.send_response(code)
        self.send_header("Content-Type", CONTENT_TYPE)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        """Answer the metrics page, or 404 for another path."""
        if self.path != PATH:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        page = cast("_Server", self.server).exporter.scrape(time.time())
        self._send(200, page.encode("utf-8"))

    def send_error(
        self,
        code: int,
        message: str | None = None,
        explain: str | None = None,
    ) -> None:
        """Answer an error with a short body and no metric.

        The base class answers 501 to a method with no ``do_`` method, so
        each method other than GET gets 405 here.

        Args:
            code: The HTTP status of the base class.
            message: The short message of the base class (not sent).
            explain: The long message of the base class (not sent).
        """
        if code == HTTPStatus.NOT_IMPLEMENTED:
            code = HTTPStatus.METHOD_NOT_ALLOWED
        self._send(code, f"{code}\n".encode())

    def log_message(self, format: str, *args: object) -> None:
        """Write no access log line. A request path is not a code."""


def make_server(exporter: Exporter, host: str, port: int) -> HTTPServer:
    """Make the page server on the loopback address.

    Args:
        exporter: The exporter that gives the page.
        host: The address. Only ``127.0.0.1`` passes.
        port: The port. 0 lets the system choose one.

    Returns:
        A server that holds its port and listens.

    Raises:
        ValueError: If the host is not ``127.0.0.1``.
            The function binds no socket.
    """
    if host != LOOPBACK:
        raise ValueError("the exporter listens on 127.0.0.1 only")
    return _Server(exporter, port)


def _stop(code: int, error: str, reason: str) -> Result:
    """Print a refusal without a call log line.

    Args:
        code: The exit code.
        error: The error code.
        reason: A fixed sentence.

    Returns:
        The exit code and no output for the dispatcher.
    """
    print(json.dumps({"error": error, "reason": reason}, sort_keys=True))
    return code, None


def serve_command(
    a: Namespace, env: Env, home: Path, record: Record
) -> Result:
    """Serve the metrics page until SIGTERM or SIGINT.

    Args:
        a: Parsed arguments: ``host`` and ``port``.
        env: Process environment, for ``HOME``.
        home: Data directory.
        record: Call-log entry. This command logs no call.

    Returns:
        Exit 0 after a stop signal. Exit 2 for a refused host or port,
        or for an ``alerts.json`` that it cannot write. Exit 3 for a
        port that another socket holds. The command prints no answer
        of its own, so it writes no call log line.
    """
    if a.host != LOOPBACK:
        return _stop(2, "refused", "the host must be 127.0.0.1")
    if not 1 <= a.port <= MAX_PORT:
        return _stop(2, "refused", "the port must be 1 to 65535")
    lib = Path(env.get("HOME") or Path.home()) / ".local/lib/muninn"
    exporter = Exporter(
        home, lib, stats_runner=lambda: run_stats(home), now=time.time()
    )
    stopping: list[int] = []

    def on_signal(signum: int, frame: FrameType | None) -> None:
        stopping.append(signum)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    try:
        server = make_server(exporter, a.host, a.port)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            return _stop(3, "busy", "another socket holds the port")
        return _stop(2, "refused", "the port cannot be bound")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    try:
        # The first answer waits for this collect, so no scrape sees an
        # empty page.
        exporter.collect(time.time())
        thread.start()
        due = time.monotonic() + COLLECT_EVERY_S
        while not stopping:
            time.sleep(TICK_S)
            if time.monotonic() >= due:
                exporter.collect(time.time())
                due = time.monotonic() + COLLECT_EVERY_S
    except OSError:
        return _stop(2, "refused", "alerts.json cannot be written")
    finally:
        if thread.is_alive():
            server.shutdown()
        server.server_close()
    return 0, None
