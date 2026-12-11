"""Rehearse who holds a busy monitoring port: Muninn or not."""

from __future__ import annotations

import http.client
import json
import socket
import subprocess
import time
import unittest
from typing import Any
from unittest import mock

from tests.monitoring_install_support import REAL_CONNECT
from tests.monitoring_port_support import (
    ARGS,
    BODY_LIMIT,
    DOCKER,
    INI,
    LocalServer,
    PortCase,
    args_text,
    config,
    ini_text,
    padded,
)
from tests.monitoring_signal_fakes import (
    CONFIG_PATH,
    LSOF,
    REAL_HTTP,
    Answer,
)

SPACES = " " * 150000
FORMS = (
    ("job_name: muninn", True),
    ("  -    job_name: muninn   ", True),
    ("- - job_name: muninn", False),
    ("-job_name: muninn", False),
    ("job_name: muninn\r", False),
)


def bad_answers() -> tuple[Answer, ...]:
    """Return the HTTP results that give no config of a Prometheus."""
    return (
        ConnectionRefusedError(),
        TimeoutError(),
        OSError(),
        http.client.BadStatusLine("x"),
        (404, b"not found"),
        (500, config("muninn")[1]),
        (200, b"<html>login</html>"),
        (200, b"\xff\xfe"),
        (200, b"[1, 2]"),
        (200, b"null"),
        (200, b'{"status": "error"}'),
        (200, b'{"status": "success", "data": []}'),
        (200, b'{"status": "success", "data": {"yaml": 7}}'),
    )


class HolderCase(PortCase):
    """Helpers for a busy port with a holder."""

    def hold(self, prometheus: str | None, grafana: str | None) -> None:
        """Make the default ports busy and give ``lsof`` their names.

        Args:
            prometheus: The name on port 9090. None keeps the port free.
            grafana: The name on port 3000. None keeps the port free.
        """
        names = {9090: prometheus, 3000: grafana}
        busy = {port: [name] for port, name in names.items() if name}
        self.connect.busy = set(busy)
        self.lsof.names = busy

    def again(self) -> None:
        """Clear the output and the records before a next run."""
        self.w.out.clear()
        self.connect.calls.clear()
        self.lsof.calls.clear()
        self.http.calls.clear()

    def install(self) -> int:
        """Run a first install with monitoring on and refuse a listener."""
        ctx = self.ctx(fresh=True, monitoring=True)
        refuse = AssertionError("the installer opened a listener")
        with (
            mock.patch.object(socket.socket, "bind", side_effect=refuse),
            mock.patch.object(socket.socket, "listen", side_effect=refuse),
        ):
            return self.run_entry(ctx, None)[0]

    def assert_short(self, timeout: Any) -> None:
        """Assert a timeout of more than 0 and of 1 second or less.

        Args:
            timeout: The timeout value of one call.
        """
        self.assertIsInstance(timeout, (int, float))
        self.assertGreater(timeout, 0)
        self.assertLessEqual(timeout, 1)

    def assert_nothing_written(self) -> None:
        """Assert that a preview made no file and no service change."""
        self.assertFalse(self.folder.exists())
        self.assertFalse(self.data.exists())
        self.assertEqual(self.fake.mutations(), [])
        self.assertEqual(self.fake.brew, [])


class MuninnTest(HolderCase):
    """A port that Muninn holds gets no line."""

    def test_preview_with_muninn_on_the_two_ports_gives_no_line(self) -> None:
        self.hold("prometheus", "grafana")
        self.http.answers = {9090: config("muninn")}
        self.assertEqual(self.preview(), 0)
        self.assert_lines()
        self.assert_nothing_written()

    def test_install_with_muninn_on_the_two_ports_gives_no_line(self) -> None:
        self.hold("prometheus", "grafana")
        self.http.answers = {9090: config("muninn")}
        self.assertEqual(self.install(), 0)
        self.assertTrue(self.fake.loaded)
        self.assert_lines()

    def test_upgrade_with_muninn_on_moved_ports_gives_no_line(self) -> None:
        self.fresh(True)
        before = self.move_ports()
        self.connect.busy = {9090, 3000, 9091, 3001}
        self.lsof.names = {
            9090: [DOCKER],
            3000: [DOCKER],
            9091: ["prometheus"],
            3001: ["grafana"],
        }
        self.http.answers = {
            9090: config("codeumbrella"),
            9091: config("muninn"),
        }
        sha = self.commit("v2")
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                self.again()
                ctx = self.ctx(upgrade=True, dry_run=dry_run)
                code, _ = self.run_entry(ctx, None, sha=sha)
                self.assertEqual(code, 0)
                self.assert_lines()
                self.assertEqual(self.connect.ports(), {9091, 3001})
                self.assertEqual(self.http.ports(), {9091})
                self.assertEqual(self.kept(), before)

    def test_the_muninn_job_decides_with_each_lsof_result(self) -> None:
        self.connect.busy = {9090}
        self.http.answers = {9090: config("muninn")}
        results: tuple[dict[int, list[str]] | None, ...] = (
            None,
            {},
            {9090: [DOCKER]},
            {9090: ["prometheus"]},
        )
        for names in results:
            with self.subTest(names=names):
                self.again()
                self.lsof.names = names
                self.assertEqual(self.preview(), 0)
                self.assert_lines()

    def test_a_job_list_with_muninn_gives_no_line(self) -> None:
        self.hold("prometheus", None)
        self.http.answers = {9090: config("node", "muninn", "other")}
        self.assertEqual(self.preview(), 0)
        self.assert_lines()

    def test_a_body_of_the_limit_size_is_a_config_answer(self) -> None:
        self.hold(DOCKER, None)
        self.http.answers = {9090: padded(BODY_LIMIT)}
        self.assertEqual(self.preview(), 0)
        self.assert_lines()


class OtherTest(HolderCase):
    """A port that a different application holds gets a line."""

    def test_preview_names_the_different_application(self) -> None:
        self.hold(DOCKER, DOCKER)
        self.http.answers = {9090: config("codeumbrella")}
        self.assertEqual(self.preview(), 0)
        self.assert_lines(
            self.line(ARGS, 9090, DOCKER),
            self.line(INI, 3000, DOCKER),
        )
        self.assert_nothing_written()

    def test_install_names_the_application_and_goes_on(self) -> None:
        self.hold(DOCKER, DOCKER)
        self.http.answers = {9090: config("codeumbrella")}
        self.assertEqual(self.install(), 0)
        self.assertTrue(self.fake.loaded)
        self.assertTrue((self.data / "monitoring.on").exists())
        self.assert_lines(
            self.line(ARGS, 9090, DOCKER),
            self.line(INI, 3000, DOCKER),
        )

    def test_a_prometheus_with_a_different_job_gets_a_line(self) -> None:
        self.hold("prometheus", None)
        self.http.answers = {9090: config("codeumbrella")}
        self.assertEqual(self.preview(), 0)
        self.assert_lines(self.line(ARGS, 9090, "prometheus"))

    def test_the_job_name_is_muninn_and_nothing_more(self) -> None:
        self.hold("prometheus", None)
        for job in ("muninn-other", "my_muninn", "muninn2"):
            with self.subTest(job=job):
                self.again()
                self.http.answers = {9090: config(job)}
                self.assertEqual(self.preview(), 0)
                self.assert_lines(self.line(ARGS, 9090, "prometheus"))

    def test_a_different_job_and_no_name_gives_a_line_with_no_name(
        self,
    ) -> None:
        self.connect.busy = {9090}
        self.http.answers = {9090: config("codeumbrella")}
        late = subprocess.TimeoutExpired(LSOF, 1)
        for error in (None, late):
            with self.subTest(error=error):
                self.again()
                self.lsof.error = error
                self.assertEqual(self.preview(), 0)
                self.assert_lines(self.line(ARGS, 9090))
                self.assertEqual(self.lsof.ports(), {9090})

    def test_no_config_answer_uses_the_name_of_lsof(self) -> None:
        self.hold(DOCKER, None)
        for answer in bad_answers():
            with self.subTest(answer=answer):
                self.again()
                self.http.answers = {9090: answer}
                self.assertEqual(self.preview(), 0)
                self.assert_lines(self.line(ARGS, 9090, DOCKER))

    def test_a_body_over_the_limit_gives_no_config_answer(self) -> None:
        self.hold(DOCKER, None)
        self.http.answers = {9090: padded(2 * BODY_LIMIT)}
        self.assertEqual(self.preview(), 0)
        self.assert_lines(self.line(ARGS, 9090, DOCKER))
        self.assertEqual(len(self.http.calls), 1)
        self.assertLessEqual(self.http.calls[0].taken, BODY_LIMIT)

    def test_a_grafana_port_with_a_different_name_gets_a_line(self) -> None:
        for name in (DOCKER, "grafana-agent", "prometheus"):
            with self.subTest(name=name):
                self.again()
                self.hold(None, name)
                self.assertEqual(self.preview(), 0)
                self.assert_lines(self.line(INI, 3000, name))

    def test_the_same_name_two_times_is_one_name(self) -> None:
        self.connect.busy = {3000}
        self.lsof.names = {3000: [DOCKER, DOCKER]}
        self.assertEqual(self.preview(), 0)
        self.assert_lines(self.line(INI, 3000, DOCKER))


class UnknownTest(HolderCase):
    """A busy port with no known holder gets the first note."""

    def setUp(self) -> None:
        super().setUp()
        self.connect.busy = {9090, 3000}

    def assert_unknown(self) -> None:
        """Run the preview and assert the first note for the two ports."""
        self.again()
        self.assertEqual(self.preview(), 0)
        self.assert_lines(self.first(ARGS, 9090), self.first(INI, 3000))
        self.assertEqual(self.lsof.ports(), {9090, 3000})
        self.assertEqual(self.http.ports(), {9090})

    def test_an_lsof_error_gives_the_first_note(self) -> None:
        errors = (
            FileNotFoundError(LSOF),
            PermissionError(),
            subprocess.TimeoutExpired(LSOF, 1),
            OSError(),
        )
        for error in errors:
            with self.subTest(error=error):
                self.lsof.error = error
                self.assert_unknown()

    def test_a_name_with_exit_code_1_gives_the_first_note(self) -> None:
        self.lsof.names = {9090: [DOCKER], 3000: [DOCKER]}
        for code in (1, 2):
            with self.subTest(code=code):
                self.lsof.code = code
                self.assert_unknown()

    def test_an_lsof_output_with_no_name_gives_the_first_note(self) -> None:
        self.lsof.names = {}
        outputs = (
            b"",
            b"\xff\xfe\n",
            b"p100\nf9\nn127.0.0.1:9090\n",
        )
        for output in outputs:
            with self.subTest(output=output):
                self.lsof.output = output
                self.assert_unknown()

    def test_two_different_names_give_the_first_note(self) -> None:
        self.lsof.names = {
            9090: [DOCKER, "nginx"],
            3000: [DOCKER, "nginx"],
        }
        self.assert_unknown()

    def test_no_config_answer_and_no_other_name_gives_the_first_note(
        self,
    ) -> None:
        results: tuple[dict[int, list[str]] | None, ...] = (
            None,
            {9090: ["prometheus"]},
        )
        for names in results:
            for answer in bad_answers():
                with self.subTest(names=names, answer=answer):
                    self.lsof.names = names
                    self.http.answers = {9090: answer}
                    self.assert_unknown()

    def test_install_with_no_known_holder_goes_on(self) -> None:
        self.http.answers = {9090: http.client.BadStatusLine("x")}
        self.lsof.error = subprocess.TimeoutExpired(LSOF, 1)
        self.assertEqual(self.install(), 0)
        self.assertTrue(self.fake.loaded)
        self.assert_lines(self.first(ARGS, 9090), self.first(INI, 3000))
        self.assertEqual(self.lsof.ports(), {9090, 3000})


class CallTest(HolderCase):
    """Each new call is short and stays on the machine."""

    def test_the_new_calls_are_short_and_local(self) -> None:
        self.hold(DOCKER, DOCKER)
        self.http.answers = {9090: config("codeumbrella")}
        self.assertEqual(self.preview(), 0)
        wanted = {
            (LSOF, "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fcn")
            for port in (9090, 3000)
        }
        found = {tuple(words) for words, _ in self.lsof.calls}
        self.assertEqual(found, wanted)
        for _, kw in self.lsof.calls:
            self.assertFalse(kw.get("shell"))
            self.assert_short(kw.get("timeout"))
        self.assertEqual(self.http.ports(), {9090})
        for call in self.http.calls:
            self.assertEqual(call.host, "127.0.0.1")
            self.assert_short(call.timeout)
            self.assertEqual(call.requests, [("GET", CONFIG_PATH)])
        for address, _ in self.connect.calls:
            self.assertEqual(address[0], "127.0.0.1")

    def test_guard_a_free_port_gets_no_new_call(self) -> None:
        self.lsof.names = {9090: [DOCKER], 3000: [DOCKER]}
        self.http.answers = {9090: config("codeumbrella")}
        self.assertEqual(self.preview(), 0)
        self.assert_lines()
        self.assertEqual(self.connect.ports(), {9090, 3000})
        self.assertEqual(self.lsof.calls, [])
        self.assertEqual(self.http.calls, [])

    def test_guard_monitoring_off_makes_no_new_call(self) -> None:
        self.hold(DOCKER, DOCKER)
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                ctx = self.ctx(fresh=True, dry_run=dry_run, monitoring=False)
                self.assertEqual(self.run_entry(ctx, None)[0], 0)
                self.assert_lines()
                self.assertEqual(self.lsof.calls, [])
                self.assertEqual(self.http.calls, [])


class RealTest(HolderCase):
    """The real HTTP call reads a test listener on 127.0.0.1."""

    def real_preview(self, body: bytes | None) -> LocalServer:
        """Run the preview with one real listener for the two ports.

        Args:
            body: The body of the config answer. None gives no answer.

        Returns:
            The listener, with its port and its requests.
        """
        server = LocalServer(self, body)
        self.write(ARGS, args_text(server.port))
        self.write(INI, ini_text(server.port))
        with (
            mock.patch("socket.create_connection", REAL_CONNECT),
            mock.patch("http.client.HTTPConnection", REAL_HTTP),
        ):
            self.assertEqual(self.preview(), 0)
        return server

    def test_a_real_config_with_the_muninn_job_gives_no_line(self) -> None:
        server = self.real_preview(config("muninn")[1])
        self.assert_lines(self.first(INI, server.port))

    def test_a_real_config_with_a_different_job_gives_a_line(self) -> None:
        server = self.real_preview(config("codeumbrella")[1])
        self.assert_lines(
            self.line(ARGS, server.port),
            self.first(INI, server.port),
        )

    def test_a_silent_real_listener_gives_the_first_note(self) -> None:
        server = self.real_preview(None)
        self.assert_lines(
            self.first(ARGS, server.port),
            self.first(INI, server.port),
        )
        self.assertTrue(server.requests)
        start = f"GET {CONFIG_PATH} ".encode()
        self.assertTrue(server.requests[0].startswith(start))


class SearchTest(HolderCase):
    """The search for the Muninn job reads each config text."""

    def seconds(self, text: str) -> float:
        """Run the preview with a config text and return its seconds."""
        self.again()
        self.hold("prometheus", None)
        body = {"status": "success", "data": {"yaml": text}}
        self.http.answers = {9090: (200, json.dumps(body).encode())}
        start = time.monotonic()
        self.assertEqual(self.preview(), 0)
        return time.monotonic() - start

    def test_long_lines_of_spaces_keep_the_search_fast(self) -> None:
        note = self.line(ARGS, 9090, "prometheus")
        for job in ("muninn", "other"):
            with self.subTest(job=job):
                text = f"{SPACES}x\n{SPACES}- {SPACES}x\n- job_name: {job}\n"
                self.assertLess(self.seconds(text), 5)
                self.assert_lines(*([note] if job == "other" else []))

    def test_guard_each_form_of_the_job_line_decides_as_before(self) -> None:
        note = self.line(ARGS, 9090, "prometheus")
        for line, found in FORMS:
            with self.subTest(line=line):
                self.seconds(f"a: 1\n{line}\nb: 2\n")
                self.assert_lines(*([] if found else [note]))


if __name__ == "__main__":
    unittest.main()
