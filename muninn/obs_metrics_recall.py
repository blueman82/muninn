"""Recall usage of AI sessions after the advisory hook text.

The counters hold a provider and a fixed command name only. The session
tags stay in memory, so no label and no file holds an actor (ADR 0004).
"""

from __future__ import annotations

from collections.abc import Mapping

from muninn.obs_metrics_page import Row, family
from muninn.obs_sessions import AI_ACTOR, LOOKUPS

__all__ = ["RecallUsage"]

PROMPT = "hook prompt"
# Each lookup command maps to one of three usage names.
_USAGE = {cmd: "know" for cmd in LOOKUPS if cmd.startswith("know ")} | {
    "search": "search",
    "open": "open",
}


class RecallUsage:
    """Count prompts and the lookups of a session after its hook text."""

    def __init__(self) -> None:
        """Start with no counts and no seen session."""
        self.prompted: set[str] = set()
        self.prompts: dict[str, int] = {}
        self.usage: dict[tuple[str, str], int] = {}

    def read(self, record: Mapping[str, object]) -> None:
        """Count one call line.

        Args:
            record: One parsed call line.
        """
        actor, cmd = record.get("actor"), record.get("cmd")
        if not (isinstance(actor, str) and isinstance(cmd, str)):
            return
        match = AI_ACTOR.fullmatch(actor)
        if match is None:
            return
        provider = match[1]
        if cmd == PROMPT:
            self.prompted.add(actor)
            self.prompts[provider] = self.prompts.get(provider, 0) + 1
            return
        name = _USAGE.get(cmd)
        if (
            name is None
            or record.get("learning") is True
            or actor not in self.prompted
        ):
            return
        key = (provider, name)
        self.usage[key] = self.usage.get(key, 0) + 1

    def lines(self) -> list[str]:
        """Write the lines of the prompt and the usage counters.

        Returns:
            The page lines of the two counters.
        """
        prompts: list[Row] = [
            ((("provider", provider),), found)
            for provider, found in sorted(self.prompts.items())
        ]
        usage: list[Row] = [
            ((("provider", provider), ("cmd", name)), found)
            for (provider, name), found in sorted(self.usage.items())
        ]
        return [
            *family("muninn_recall_prompts_total", "counter", prompts),
            *family("muninn_recall_usage_total", "counter", usage),
        ]
