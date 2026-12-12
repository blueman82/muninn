"""Guard the rule that gives the mark in the name of a port holder."""

from __future__ import annotations

import unittest

from install.steps_monitoring import MARK
from tests.monitoring_port_support import INI
from tests.test_monitoring_holder_name import NameCase

# An ASCII space has no glyph, but Python gives True for it.
PRINTABLE = (
    "com docker",
    "com  docker",
)
# Python gives False for ``str.isprintable`` of each of these characters.
NOT_PRINTABLE = (
    chr(0xA0),
    chr(0x2009),
    chr(0x1B),
)


class MarkRuleTest(NameCase):
    """The note uses ``str.isprintable`` to choose the mark."""

    def test_guard_the_mark_is_a_question_mark(self) -> None:
        self.assertEqual(MARK, "?")

    def test_guard_a_printable_character_prints_as_itself(self) -> None:
        for name in PRINTABLE:
            with self.subTest(name=ascii(name)):
                self.assertTrue(name.isprintable())
                self.again()
                self.hold(None, name)
                self.assertEqual(self.preview(), 0)
                self.assert_lines(self.line(INI, 3000, name))

    def test_guard_a_not_printable_character_prints_the_mark(
        self,
    ) -> None:
        for char in NOT_PRINTABLE:
            with self.subTest(char=ascii(char)):
                self.assertFalse(char.isprintable())
                self.again()
                self.hold(None, f"com{char}docker")
                self.assertEqual(self.preview(), 0)
                shown = f"com{MARK}docker"
                self.assert_lines(self.line(INI, 3000, shown))


if __name__ == "__main__":
    unittest.main()
