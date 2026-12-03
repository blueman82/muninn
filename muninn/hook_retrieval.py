"""Static prompt guidance for advisory retrieval mode."""

from __future__ import annotations

from pathlib import Path

from muninn.hook_context import as_payload

# Owner switches in the data dir. The prompt hook and doctor read only
# whether they exist.
RECALL_OFF = "recall.off"  # UserPromptSubmit prints {}
RECALL_ADVISORY = "recall.advisory"  # search guidance, no recall block
MODE_OFF = "off"
MODE_ADVISORY = "advisory"
MODE_ON = "on"
RETRIEVAL_HINT = (
    "<muninn-retrieval>\n"
    'For project context/knowledge retrieval run `muninn search "<terms>"`;'
    " refine or widen if needed. For owner decisions, start with"
    " `--kind prompt`; for assistant reports, use `--kind reply`.\n"
    "open retrievals with `muninn open REF --context 3`. For K_ IDs,"
    " use `muninn know show --proof K_ID` and open cited originals; E_ IDs"
    " are not open refs. Previews only help you navigate—support past claims"
    " with opened originals.\n"
    "If history doesn't matter, skip. If relevant evidence is missing,"
    " say unknown.\n"
    "</muninn-retrieval>"
)


def recall_mode(home: Path) -> str:
    """Return the prompt recall mode that the owner set.

    Args:
        home: Data directory.

    Returns:
        ``off`` when ``recall.off`` exists, else ``advisory`` when
        ``recall.advisory`` exists, else ``on``.
    """
    if (home / RECALL_OFF).exists():
        return MODE_OFF
    if (home / RECALL_ADVISORY).exists():
        return MODE_ADVISORY
    return MODE_ON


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
