"""Names for the origin of stored data and the refs that carry it.

The local data has the origin ``local``. Data of a bundle has the first 12
hex characters of the store id of its owner. A ref, a session id or a
knowledge id of imported data ends with ``@ORIGIN``.
"""

from __future__ import annotations

import re

__all__ = ["LOCAL", "SEPARATOR", "join", "of_id", "split"]

LOCAL = "local"
SEPARATOR = "@"
_SUFFIX = re.compile(r"^(?P<base>.+)@(?P<origin>[0-9a-f]{12})$", re.DOTALL)


def split(value: str) -> tuple[str, str]:
    """Split a ref, session id or knowledge id into its base and origin.

    Args:
        value: The text, with or without an ``@ORIGIN`` end.

    Returns:
        The text without the origin end, and the origin (``local`` when the
        text has no origin end).
    """
    found = _SUFFIX.match(value)
    if found is None:
        return value, LOCAL
    return found["base"], found["origin"]


def join(base: str, origin: str) -> str:
    """Add the ``@ORIGIN`` end to a text of imported data.

    Args:
        base: A ref, session id or knowledge id with no origin end.
        origin: The origin id.

    Returns:
        ``base`` itself for the local origin, else ``base@origin``.
    """
    return base if origin == LOCAL else f"{base}{SEPARATOR}{origin}"


def of_id(value: str) -> str:
    """Return the origin that the end of a text names.

    Args:
        value: A ref, session id or knowledge id.

    Returns:
        The origin id, ``local`` when the text has no origin end.
    """
    return split(value)[1]
