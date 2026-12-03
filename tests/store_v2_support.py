"""Build a real schema-2 store, so tests can check its migration.

The DDL below is a frozen copy of the schema-2 transcript tables. The
knowledge part lives in ``tests.store_v2_knowledge``. Each store that
this text makes has a schema-2 layout fingerprint. The runtime accepted
these fingerprints before schema 3.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
from pathlib import Path

from muninn import platform_io, store
from tests.store_v2_knowledge import V2_DECISION_SQL, V2_KNOWLEDGE_SQL

V2_SCOPE_SQL = r"""
CREATE TABLE scope (id INTEGER PRIMARY KEY,
  key TEXT NOT NULL UNIQUE,  -- main-worktree realpath | bare cwd | 'global'
                             -- | 'loop:<id>' (kind 'dir')
  label TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('git','dir','global')));
"""

V2_SOURCES_SQL = r"""
CREATE TABLE scope_path (cwd TEXT PRIMARY KEY,
  scope_id INTEGER NOT NULL REFERENCES scope(id),
  method TEXT NOT NULL
    CHECK (method IN ('git','worktree','prefix','cwd','alias')));
CREATE TABLE source (id INTEGER PRIMARY KEY,
  provider TEXT NOT NULL CHECK (provider IN ('codex','claude','cursor')),
  thread_id TEXT NOT NULL,     -- codex line-1 payload.id | claude sessionId
  session_root TEXT NOT NULL,  -- codex payload.session_id | claude sessionId
  parent_thread_id TEXT, forked_from_id TEXT,
  thread_class TEXT NOT NULL
    CHECK (thread_class IN ('primary','subagent','reviewer','other')),
  class_reason TEXT NOT NULL,  -- 'thread_source=user' | 'path:subagents' | ...
  replay_mode TEXT NOT NULL CHECK (replay_mode IN
    ('none','ordinal','history_base','content_prefix','unverified')),
  replay_before INTEGER,       -- codex subagent_history_start_ordinal
  root TEXT NOT NULL
    CHECK (root IN ('codex-sessions','codex-archived','claude-projects',
                    'cursor-imports')),
  path TEXT NOT NULL,          -- relative to root; mutable (archive moves)
  first_line_sha256 TEXT NOT NULL, ino INTEGER NOT NULL,
  size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
  cursor_bytes INTEGER NOT NULL DEFAULT 0,
  cursor_line INTEGER NOT NULL DEFAULT 0,  -- after last \n-terminated line
  anchor_offset INTEGER, anchor_sha256 TEXT,  -- last committed line
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','missing')),
  skipped_lines INTEGER NOT NULL DEFAULT 0,
  classifier_version INTEGER NOT NULL,
  first_seen REAL NOT NULL, last_seen REAL NOT NULL,
  parse_state TEXT,  -- ingest resume state (JSON ids and paths, no text)
  UNIQUE (provider, thread_id), UNIQUE (root, path));
CREATE INDEX source_session ON source(provider, session_root);
CREATE TABLE usage (  -- muninn invocations seen at ingest; counts only
  source_id INTEGER PRIMARY KEY REFERENCES source(id) ON DELETE CASCADE,
  provider TEXT NOT NULL CHECK (provider IN ('codex','claude','cursor')),
  session_root TEXT NOT NULL,
  calls INTEGER NOT NULL DEFAULT 0,
  errors INTEGER NOT NULL DEFAULT 0,  -- codex outputs with a failed exit
  last_ts TEXT);
CREATE TABLE source_issue (
  source_id INTEGER NOT NULL REFERENCES source(id) ON DELETE CASCADE,
  line INTEGER NOT NULL, at REAL NOT NULL,  -- codes only, never text
  code TEXT NOT NULL
    CHECK (code IN ('line_too_large','invalid_json','too_deep','not_object')),
  PRIMARY KEY (source_id, line));
CREATE TABLE event (id INTEGER PRIMARY KEY,
  source_id INTEGER NOT NULL REFERENCES source(id),
  line INTEGER NOT NULL, part INTEGER NOT NULL,  -- 1-based JSONL line; 1-based
                                                 -- event index within the line
  byte_offset INTEGER NOT NULL,      -- start of the line in the file
  line_sha256 TEXT NOT NULL,         -- sha256(line w/o \r\n): record_hash
  seq INTEGER NOT NULL,              -- codex record 'ordinal' (else line)
  ts TEXT,                           -- provider UTC timestamp
  role TEXT NOT NULL CHECK (role IN ('user','assistant')),
  kind TEXT NOT NULL CHECK (kind IN
    ('prompt','reply','tool_call','harness','delegation','tool_error')),
  tag TEXT,                          -- harness tag or tool name
  scope_id INTEGER NOT NULL REFERENCES scope(id),
  cwd TEXT,                          -- exact cwd string in effect
  parent_event_id INTEGER,           -- tool_error -> its tool_call; no FK
  flags INTEGER NOT NULL DEFAULT 0,  -- 1 injected-block marker, 2 redacted,
                                     -- 4 truncated (>64 KiB)
  text TEXT NOT NULL, UNIQUE (source_id, line, part));
CREATE INDEX event_scope_ts ON event(scope_id, ts);
CREATE INDEX event_cwd ON event(cwd);
CREATE VIRTUAL TABLE event_fts USING fts5(text,
  content='event', content_rowid='id',
  tokenize='unicode61 remove_diacritics 2');
INSERT INTO event_fts(event_fts, rank) VALUES ('secure-delete', 1);
CREATE TRIGGER event_ai AFTER INSERT ON event BEGIN
  INSERT INTO event_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TRIGGER event_ad AFTER DELETE ON event BEGIN
  INSERT INTO event_fts(event_fts, rowid, text)
    VALUES ('delete', old.id, old.text); END;
CREATE TRIGGER event_immutable BEFORE UPDATE ON event BEGIN
  SELECT RAISE(ABORT, 'event is immutable'); END;
"""

V2_TOMBSTONE_SQL = r"""
CREATE TABLE tombstone (id INTEGER PRIMARY KEY,
  created_at REAL NOT NULL, provider TEXT NOT NULL,
  level TEXT NOT NULL CHECK (level IN ('session','thread','line')),
  session_root TEXT, thread_id TEXT, line INTEGER, line_sha256 TEXT,
  CHECK ((level = 'session' AND session_root IS NOT NULL)
      OR (level = 'thread' AND thread_id IS NOT NULL)
      OR (level = 'line' AND thread_id IS NOT NULL AND line IS NOT NULL
          AND line_sha256 IS NOT NULL)));
CREATE INDEX tombstone_session ON tombstone(provider, session_root);
CREATE INDEX tombstone_thread ON tombstone(provider, thread_id);
"""

V2_SQL = (
    V2_SCOPE_SQL
    + V2_SOURCES_SQL
    + V2_TOMBSTONE_SQL
    + V2_KNOWLEDGE_SQL
    + V2_DECISION_SQL
)

# The layout fingerprints of schema-2 stores, as the runtime knew them.
V2_SHAPES = frozenset(
    {
        "ec7fd6d4a91b3ac65fe10b54ecdd36372213a0427cb6cab0d4e2400f613be1e9",
        "37baee7221debd915fe5ba1ee2ba88ff3dea7f3f3a8bf6c219f5b7d6df01f06f",
        "6f6dc97dce9dd9ce09ef4429b10f7d70245826b2d4b132c28e4676e21bdf91c8",
    }
)


def fingerprint(conn: sqlite3.Connection) -> str:
    """Hash the schema text of a store the way the runtime did.

    Args:
        conn: Any connection to the store.

    Returns:
        The hex SHA-256 of the ordered schema rows.
    """
    rows = [
        tuple(row)
        for row in conn.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_schema "
            "WHERE sql IS NOT NULL ORDER BY type,name"
        )
    ]
    encoded = json.dumps(rows, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def make_v2_store(path: Path) -> None:
    """Create a private, empty schema-2 store at ``path``.

    Args:
        path: The database file. It must not exist yet.
    """
    store.ensure_private_dir(path.parent)
    fd = platform_io.open_private(path, os.O_CREAT | os.O_EXCL | os.O_RDWR)
    os.close(fd)
    raw = sqlite3.connect(path, isolation_level=None)
    with contextlib.closing(raw) as conn:
        conn.executescript(V2_SQL)
        conn.execute("PRAGMA user_version=2")


def open_raw(path: Path) -> sqlite3.Connection:
    """Open a store file with no format check, for setup and inspection.

    Args:
        path: The database file.

    Returns:
        An autocommit connection whose rows are ``sqlite3.Row``.
    """
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def add_v2_scope(conn: sqlite3.Connection, key: str = "/repo") -> int:
    """Insert one git scope into a schema-2 store.

    Args:
        conn: Connection from ``open_raw``.
        key: The scope key.

    Returns:
        The scope id.
    """
    cursor = conn.execute(
        "INSERT INTO scope(key, label, kind) VALUES (?, ?, 'git')",
        (key, key.rsplit("/", 1)[-1] or key),
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def add_v2_source(
    conn: sqlite3.Connection,
    thread_id: str,
    *,
    status: str = "active",
    path: str | None = None,
) -> int:
    """Insert one primary Codex source into a schema-2 store.

    Args:
        conn: Connection from ``open_raw``.
        thread_id: Thread id, also the session root.
        status: ``active`` or ``missing``.
        path: Path under the sessions root. The default is the thread id
            with ``.jsonl``.

    Returns:
        The source id.
    """
    cursor = conn.execute(
        "INSERT INTO source(provider, thread_id, session_root,"
        " thread_class, class_reason, replay_mode, root, path,"
        " first_line_sha256, ino, size, mtime_ns, status,"
        " classifier_version, first_seen, last_seen)"
        " VALUES ('codex', ?, ?, 'primary', 'thread_source=user', 'none',"
        " 'codex-sessions', ?, 'h', 1, 1, 1, ?, 1, 0, 0)",
        (thread_id, thread_id, path or f"{thread_id}.jsonl", status),
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def add_v2_event(
    conn: sqlite3.Connection,
    source_id: int,
    scope_id: int,
    line: int,
    text: str,
    *,
    flags: int = 0,
    kind: str = "prompt",
) -> int:
    """Insert one event, with its own text, into a schema-2 store.

    Args:
        conn: Connection from ``open_raw``.
        source_id: The owning source.
        scope_id: The owning scope.
        line: The 1-based transcript line.
        text: The event text.
        flags: The event flags.
        kind: The event kind.

    Returns:
        The event id.
    """
    role = "assistant" if kind == "reply" else "user"
    cursor = conn.execute(
        "INSERT INTO event(source_id, line, part, byte_offset, line_sha256,"
        " seq, ts, role, kind, scope_id, cwd, flags, text)"
        " VALUES (?, ?, 1, 0, ?, ?, '2026-01-02T03:04:05.678Z', ?, ?, ?,"
        " '/repo', ?, ?)",
        (
            source_id,
            line,
            hashlib.sha256(f"line {line}".encode()).hexdigest(),
            line,
            role,
            kind,
            scope_id,
            flags,
            text,
        ),
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid
