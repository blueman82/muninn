"""The port limits of ``muninn metrics serve``.

The test writes the limits as numbers and does not read them from the code.
Thus an incorrect limit in the code makes a test bad. A simulated server
takes the place of the socket, so no test opens a port.
"""

from __future__ import annotations

import contextlib
import io
import signal
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

from muninn import obs_metrics_http

REFUSED = (-1, 0, 65536, 70000)
ACCEPTED = (1, 65535)


class PortLimitTests(unittest.TestCase):
    """The command accepts the ports 1 to 65535 and refuses all others."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "data"
        self.home.mkdir(mode=0o700)
        self.served: list[int] = []
        # The command installs its own handlers in this process.
        for number in (signal.SIGTERM, signal.SIGINT):
            before = signal.getsignal(number)
            self.addCleanup(signal.signal, number, before)

    def simulated_server(
        self, exporter: object, host: str, port: int
    ) -> mock.Mock:
        """Note the port and ask the command to stop.

        The command installs its signal handlers before it makes the server.
        Thus the signal only sets the stop flag, and the command ends at once.

        Args:
            exporter: The exporter of the page (not used).
            host: The address (not used).
            port: The port that went through the limit check.

        Returns:
            A server that opens no socket.
        """
        self.served.append(port)
        signal.raise_signal(signal.SIGTERM)
        return mock.Mock()

    def exit_code(self, port: int) -> int:
        """Run the serve command with the simulated server.

        Args:
            port: The port to serve on.

        Returns:
            The exit code of the command.
        """
        args = Namespace(host="127.0.0.1", port=port)
        env = {"HOME": str(self.root)}
        server = mock.patch.object(
            obs_metrics_http, "make_server", side_effect=self.simulated_server
        )
        with server, contextlib.redirect_stdout(io.StringIO()):
            code, _ = obs_metrics_http.serve_command(args, env, self.home, {})
        return code

    def test_ports_out_of_the_limits_are_refused(self) -> None:
        for port in REFUSED:
            with self.subTest(port=port):
                code = self.exit_code(port)
                self.assertEqual(code, 2, f"port {port} must be refused")

    def test_ports_at_the_limits_are_accepted(self) -> None:
        for port in ACCEPTED:
            with self.subTest(port=port):
                self.served.clear()
                code = self.exit_code(port)
                self.assertEqual(code, 0, f"port {port} must be accepted")
                self.assertEqual(self.served, [port])


if __name__ == "__main__":
    unittest.main()
