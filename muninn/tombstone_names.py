"""Names of the tombstone journal and of the content tag."""

from __future__ import annotations

TOMBSTONE_FILE = "tombstones.jsonl"
# A line tombstone whose hash starts with this (SHA-256 of role and text)
# blocks one event's content rather than one byte-exact line. Its line
# number is 0, which no transcript line has (they start at 1), so a
# content tag never collides with a line tombstone.
CONTENT_PREFIX = "ev2:"
