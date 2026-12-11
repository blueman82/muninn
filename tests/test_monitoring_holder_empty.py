"""Rehearse the note for an ``lsof`` line with an empty name."""

from __future__ import annotations

import unittest

from tests.monitoring_port_support import ARGS, INI, PortCase, config

# Each line that starts with ``c`` has no name after it.
ONLY_C = (
    b"c\n",
    b"c",
    b"c\nc\n",
    b"p100\nc\nf9\nn127.0.0.1:9090\n",
    b"p100\nc\nf9\nn*:9090\np101\nc\nf9\nn*:9090\n",
)
MIXED = (
    b"p100\nc\nf9\nn*:9090\np101\ncnginx\nf9\nn*:9090\n",
    b"p100\ncnginx\nf9\nn*:9090\np101\nc\nf9\nn*:9090\n",
)
NAMED = (
    (b"p100\ncnginx\nf9\nn*:9090\n", "nginx"),
    (b"cc\n", "c"),
    (b"ccc\n", "cc"),
)
NO_ANSWER = (404, b"not found")


class EmptyCase(PortCase):
    """Helpers for a busy port with one ``lsof`` output."""

    def show(self, output: bytes, *ports: int) -> None:
        """Run the preview with one ``lsof`` output for each busy port.

        Args:
            output: The bytes that the fake ``lsof`` prints.
            *ports: Each port that answers.
        """
        self.w.out.clear()
        self.lsof.calls.clear()
        self.connect.busy = set(ports)
        self.lsof.output = output
        self.assertEqual(self.preview(), 0)


class EmptyNameTest(EmptyCase):
    """An empty name from ``lsof`` is no name of the holder."""

    def test_only_c_on_the_grafana_port_gives_the_first_note(self) -> None:
        for output in ONLY_C:
            with self.subTest(output=output):
                self.show(output, 3000)
                self.assert_lines(self.first(INI, 3000))
                self.assertEqual(self.lsof.ports(), {3000})

    def test_only_c_and_no_config_answer_gives_the_first_note(self) -> None:
        for answer in (None, NO_ANSWER):
            for output in ONLY_C:
                with self.subTest(answer=answer, output=output):
                    self.http.answers = {9090: answer} if answer else {}
                    self.show(output, 9090)
                    self.assert_lines(self.first(ARGS, 9090))
                    self.assertEqual(self.lsof.ports(), {9090})

    def test_only_c_on_the_two_ports_gives_two_first_notes(self) -> None:
        for output in ONLY_C:
            with self.subTest(output=output):
                self.show(output, 9090, 3000)
                self.assert_lines(
                    self.first(ARGS, 9090),
                    self.first(INI, 3000),
                )

    def test_install_with_only_c_gives_the_first_note_and_goes_on(
        self,
    ) -> None:
        self.connect.busy = {9090, 3000}
        self.lsof.output = ONLY_C[0]
        ctx = self.ctx(fresh=True, monitoring=True)
        self.assertEqual(self.run_entry(ctx, None)[0], 0)
        self.assertTrue(self.fake.loaded)
        self.assert_lines(self.first(ARGS, 9090), self.first(INI, 3000))


class EmptyGuardTest(EmptyCase):
    """Each other result of ``lsof`` gives the same line as before."""

    def test_guard_a_different_job_and_only_c_gives_a_line_with_no_name(
        self,
    ) -> None:
        self.http.answers = {9090: config("codeumbrella")}
        for output in ONLY_C:
            with self.subTest(output=output):
                self.show(output, 9090)
                self.assert_lines(self.line(ARGS, 9090))

    def test_guard_the_muninn_job_and_only_c_gives_no_line(self) -> None:
        self.http.answers = {9090: config("muninn")}
        for output in ONLY_C:
            with self.subTest(output=output):
                self.show(output, 9090)
                self.assert_lines()

    def test_guard_an_empty_name_and_a_name_give_the_first_note(self) -> None:
        for output in MIXED:
            with self.subTest(output=output):
                self.show(output, 9090, 3000)
                self.assert_lines(
                    self.first(ARGS, 9090),
                    self.first(INI, 3000),
                )

    def test_guard_one_name_prints_as_before(self) -> None:
        for output, name in NAMED:
            with self.subTest(output=output):
                self.show(output, 9090, 3000)
                self.assert_lines(
                    self.line(ARGS, 9090, name),
                    self.line(INI, 3000, name),
                )


if __name__ == "__main__":
    unittest.main()
