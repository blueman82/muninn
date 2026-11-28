"""Check that the guard refuses text that the shell expands to file names."""

from __future__ import annotations

import json
import unittest

from muninn import review_guard

LAUNCHER = "/opt/muninn/bin/muninn"


def judge(arguments: str) -> bool:
    """Judge one Bash call of the launcher with these arguments."""
    command = f"{LAUNCHER} {arguments}"
    call = {"tool_name": "Bash", "tool_input": {"command": command}}
    return review_guard.allowed(json.dumps(call), LAUNCHER)


class ExpansionTests(unittest.TestCase):
    """Only quoted or escaped wildcard characters pass."""

    def test_unquoted_expansion_is_refused(self) -> None:
        for arguments in (
            "search why?",
            "open x /etc/*",
            "open x /etc/host?",
            "open x /etc/[a-z]hosts",
            "open x /etc/{a,b}",
            "open x ~/notes",
            "open x ~root",
            "open x ^a",
            "open x a#",
            "open x =ls",
            "open x 'a'*",
            "open x \\'*\\'",
            'search "a\\"" *',
            "search # '\n*",
        ):
            with self.subTest(arguments=arguments):
                self.assertFalse(judge(arguments))

    def test_quoted_and_escaped_text_passes(self) -> None:
        for arguments in (
            "search 'why * ? [x] {y} ~z ^ # =w'",
            'search "is it *.py?"',
            "search what\\?",
            "quote-check codex:t:2.1 'a [draft] #1'",
            "search zebra --session=abc --all-projects",
        ):
            with self.subTest(arguments=arguments):
                self.assertTrue(judge(arguments))


if __name__ == "__main__":
    unittest.main()
