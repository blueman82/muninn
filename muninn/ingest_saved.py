"""Read the saved file behind a Claude ``<persisted-output>`` preview.

Claude Code writes a long tool output to
``<session>/tool-results/<name>`` and puts a preview in the transcript.
Muninn reads that file so the event holds the whole output. It reads only a
regular file under the session folder and follows no link.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path, PurePosixPath

from muninn import scrub_spans
from muninn.event_model import FLAG_MARKERS, EventRec
from muninn.ingest_model import Work
from muninn.platform_io import open_regular

PREVIEW = "<persisted-output>"
FOLDER = "tool-results"
_SAVED = re.compile(r"saved to:[ \t]*([^\r\n]+)")


def _name(text: str, call_id: str | None) -> str | None:
    """Return the base name of the saved file, or None when there is none."""
    found = _SAVED.search(text)
    name = PurePosixPath(found.group(1).strip()).name if found else ""
    if not name or name in (".", ".."):
        return f"{call_id}.txt" if call_id else None
    return name


def _plain(part: str) -> bool:
    """Tell whether a text is one plain path component."""
    return bool(part) and "/" not in part and "\\" not in part and part != ".."


def saved_path(
    provider: str,
    transcript: Path,
    session_root: str,
    text: str,
    call_id: str | None,
) -> Path | None:
    """Return the path of the saved file that a preview names.

    Args:
        provider: The provider of the transcript.
        transcript: The transcript file.
        session_root: The session id, which names the session folder.
        text: The text of a ``tool_output`` event.
        call_id: The call that the output answers.

    Returns:
        The path under the session folder, or None when the text is no
        preview or names no usable file.
    """
    if provider != "claude" or not text.lstrip().startswith(PREVIEW):
        return None
    name = _name(text, call_id)
    if name is None or not _plain(name) or not _plain(session_root):
        return None
    return transcript.parent / session_root / FOLDER / name


def read_file(path: Path, transcript: Path) -> tuple[str, bytes] | None:
    """Read a saved file as text, with no link followed.

    Args:
        path: The saved file.
        transcript: The transcript, whose folder bounds the read.

    Returns:
        The decoded text and the file bytes, or None when the file is not a
        readable regular file under the transcript folder.
    """
    try:
        with open_regular(path, root=transcript.parent) as handle:
            data = handle.read()
    except OSError:
        return None
    return data.decode("utf-8", "replace"), data


def read_saved(
    w: Work, ev: EventRec, scrubs: scrub_spans.Spans
) -> str | None:
    """Read the whole text of the saved file of a preview event.

    Args:
        w: The source being read.
        ev: A ``tool_output`` event.
        scrubs: The scrub spans, to apply to the file text.

    Returns:
        The file text, or None when the event keeps its preview.
    """
    path = saved_path(
        w.info.provider, w.path, w.info.session_root, ev.text, ev.call_id
    )
    found = None if path is None else read_file(path, w.path)
    if found is None:
        return None
    text, data = found
    key = (scrub_spans.FILE, hashlib.sha256(data).hexdigest())
    if key in scrubs:
        text = scrub_spans.apply_text(text, scrubs[key])
    if not text or any(m in text for m in FLAG_MARKERS):
        return None
    return text
