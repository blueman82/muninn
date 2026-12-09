"""The two prompt modes, off and advisory, and the advisory guidance."""

from __future__ import annotations

from pathlib import Path

from muninn.hook_context import as_payload

# Owner switches in the data dir. The prompt hook and doctor read only
# whether they exist.
RECALL_OFF = "recall.off"  # UserPromptSubmit prints {}
RECALL_ADVISORY = "recall.advisory"  # same as no file: search guidance
MODE_OFF = "off"
MODE_ADVISORY = "advisory"
RETRIEVAL_HINT = (
    "<muninn-retrieval>\n"
    "For recorded decisions, preferences and rules, run `muninn know search"
    ' "<words>"`; check a K_ ID with `muninn know show --proof K_ID` and'
    " open its cited originals.\n"
    "For what earlier sessions said, tried or built, run `muninn search"
    ' "<words>"`; refine or widen if needed. For what the owner said,'
    " use `--kind prompt`; for assistant reports, use `--kind reply`. Open a"
    " hit with `muninn open REF --context 3`; E_ IDs are not open refs.\n"
    "For the exact words of a file or command output that a session saw,"
    " read `tool_output_hits` in the `search` answer, or use `--kind"
    " tool_output`.\n"
    "Previews only help you navigate: support past claims with opened"
    " originals. If history doesn't matter, skip. If relevant evidence is"
    " missing, say unknown.\n"
    "</muninn-retrieval>"
)


def recall_mode(home: Path) -> str:
    """Return the prompt recall mode that the owner set.

    Args:
        home: Data directory.

    Returns:
        ``off`` when ``recall.off`` exists, else ``advisory``.
    """
    return MODE_OFF if (home / RECALL_OFF).exists() else MODE_ADVISORY


def advisory_output(payload: object) -> dict[str, object]:
    """Return guidance for an ordinary prompt without opening the store."""
    prompt = as_payload(payload).get("prompt")
    if (
        not isinstance(prompt, str)
        or not prompt.strip()
        or prompt.lstrip().startswith("/")
    ):
        return {}
    return {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": RETRIEVAL_HINT,
        }
    }
