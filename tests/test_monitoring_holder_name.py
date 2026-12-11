"""Rehearse the name of the holder in the note for a busy port."""

from __future__ import annotations

import unittest

from tests.monitoring_port_support import ARGS, DOCKER, INI, PortCase, config

# Python gives False for ``str.isprintable`` of each of these characters.
HIDDEN = (
    "\x01",
    "\x07",
    "\x08",
    "\t",
    "\x1b",
    "\x7f",
    "\x9b",
    "\xa0",
    chr(0x200B),
    chr(0x202E),
    chr(0xFEFF),
    chr(0xE000),
)
# Python ends a line of text at each of these characters.
LINE_ENDS = (
    "\n",
    "\r",
    "\x0b",
    "\x0c",
    "\x1c",
    "\x1d",
    "\x1e",
    "\x85",
    chr(0x2028),
    chr(0x2029),
)
SEQUENCES = (
    ("\x1b[2J\x1b[31mnginx\x07", "?[2J?[31mnginx?"),
    ("a\x1b\x07b", "a??b"),
    ("\x1b\x1b", "??"),
    (chr(0x202E) + "gnp.exe", "?gnp.exe"),
)
READABLE = (
    DOCKER,
    "Google Chrome H",
    "café-ñ",
    "日本語",
    "a?b",
    "node_exporter-1.8",
    "x~!@#$%^&*()[]{}",
)
NEAR_GRAFANA = (
    "grafana\x1b",
    "\x1bgrafana",
    "graf\x1bana",
)


class NameCase(PortCase):
    """Helpers for a busy port with a holder name."""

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
        """Run a first install with monitoring on."""
        ctx = self.ctx(fresh=True, monitoring=True)
        return self.run_entry(ctx, None)[0]


class HiddenTest(NameCase):
    """A hidden character of the name prints as a question mark."""

    def test_each_hidden_character_prints_as_one_mark(self) -> None:
        self.http.answers = {9090: config("codeumbrella")}
        for char in HIDDEN:
            with self.subTest(char=ascii(char)):
                self.again()
                name = f"com{char}docker"
                self.hold(name, name)
                self.assertEqual(self.preview(), 0)
                self.assert_lines(
                    self.line(ARGS, 9090, "com?docker"),
                    self.line(INI, 3000, "com?docker"),
                )

    def test_each_hidden_character_of_a_sequence_gets_its_mark(self) -> None:
        for name, clean in SEQUENCES:
            with self.subTest(name=ascii(name)):
                self.again()
                self.hold(None, name)
                self.assertEqual(self.preview(), 0)
                self.assert_lines(self.line(INI, 3000, clean))

    def test_no_config_answer_prints_the_name_with_marks(self) -> None:
        name, clean = SEQUENCES[0]
        self.hold(name, None)
        self.assertEqual(self.preview(), 0)
        self.assert_lines(self.line(ARGS, 9090, clean))

    def test_install_prints_the_name_with_marks(self) -> None:
        name, clean = SEQUENCES[0]
        self.hold(name, name)
        self.http.answers = {9090: config("codeumbrella")}
        self.assertEqual(self.install(), 0)
        self.assertTrue(self.fake.loaded)
        self.assert_lines(
            self.line(ARGS, 9090, clean),
            self.line(INI, 3000, clean),
        )


class DecisionTest(NameCase):
    """The name from ``lsof`` decides the holder, not the printed name."""

    def test_a_hidden_character_in_the_grafana_name_gets_a_line(self) -> None:
        for name in NEAR_GRAFANA:
            with self.subTest(name=ascii(name)):
                self.again()
                self.hold(None, name)
                self.assertEqual(self.preview(), 0)
                clean = name.replace("\x1b", "?")
                self.assert_lines(self.line(INI, 3000, clean))

    def test_a_hidden_character_in_the_prometheus_name_gets_a_line(
        self,
    ) -> None:
        self.hold("prometheus\x07", None)
        self.assertEqual(self.preview(), 0)
        self.assert_lines(self.line(ARGS, 9090, "prometheus?"))

    def test_guard_names_with_different_hidden_characters_are_two_names(
        self,
    ) -> None:
        self.connect.busy = {3000}
        self.lsof.names = {3000: ["a\x01", "a\x02"]}
        self.assertEqual(self.preview(), 0)
        self.assert_lines(self.first(INI, 3000))


class GuardTest(NameCase):
    """A name with no hidden character prints as before."""

    def test_guard_a_readable_name_prints_as_before(self) -> None:
        self.http.answers = {9090: config("codeumbrella")}
        for name in READABLE:
            with self.subTest(name=name):
                self.again()
                self.hold(name, name)
                self.assertEqual(self.preview(), 0)
                self.assert_lines(
                    self.line(ARGS, 9090, name),
                    self.line(INI, 3000, name),
                )

    def test_guard_a_line_end_in_the_name_prints_no_hidden_character(
        self,
    ) -> None:
        for char in LINE_ENDS:
            with self.subTest(char=ascii(char)):
                self.again()
                self.hold(None, f"com{char}docker")
                self.assertEqual(self.preview(), 0)
                notes = self.notes()
                self.assertEqual(len(notes), 1, notes)
                self.assertTrue(notes[0].isprintable(), ascii(notes[0]))


if __name__ == "__main__":
    unittest.main()
