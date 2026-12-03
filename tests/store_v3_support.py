"""Build a real schema-3 store, so tests can check its migration.

The DDL below is a frozen copy of the schema-3 transcript tables and the
schema-3 format marker. The knowledge and decision tables come from the
runtime, because schema 4 does not change them. A store that this text
makes has the layout of a new schema-3 store.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import sqlite3
import zlib
from pathlib import Path

from muninn import platform_io, store
from muninn.store_decision_schema import DECISION_SQL
from muninn.store_knowledge_schema import KNOWLEDGE_SQL

V3_SCOPE_SQL = r"""
CREATE TABLE scope (id INTEGER PRIMARY KEY,
  key TEXT NOT NULL UNIQUE,  -- main-worktree realpath | bare cwd | 'global'
                             -- | 'loop:<id>' (kind 'dir')
  label TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('git','dir','global')));
"""

V3_SOURCES_SQL = r"""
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
"""

V3_TOMBSTONE_SQL = r"""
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

V3_TEXT_TABLES_SQL = r"""
CREATE TABLE event_text (id INTEGER PRIMARY KEY,
  key TEXT NOT NULL UNIQUE,  -- hex SHA-256 with a label
  text TEXT NOT NULL);
CREATE TABLE raw_line (id INTEGER PRIMARY KEY,
  key TEXT NOT NULL UNIQUE,  -- hex SHA-256 with a label
  body BLOB NOT NULL);       -- zlib of the line bytes without CR or LF
CREATE TABLE source_line (
  source_id INTEGER NOT NULL REFERENCES source(id) ON DELETE CASCADE,
  line INTEGER NOT NULL,     -- 1-based JSONL line
  raw_id INTEGER NOT NULL REFERENCES raw_line(id),
  PRIMARY KEY (source_id, line));
CREATE INDEX source_line_raw ON source_line(raw_id);
CREATE TABLE raw_backfill (  -- sources with old lines still to archive
  source_id INTEGER PRIMARY KEY REFERENCES source(id) ON DELETE CASCADE);
CREATE TABLE event_row (id INTEGER PRIMARY KEY,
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
  text_id INTEGER NOT NULL REFERENCES event_text(id),
  UNIQUE (source_id, line, part));
"""

V3_EVENT_FTS_SQL = r"""
CREATE VIRTUAL TABLE event_fts USING fts5(text,
  content='event', content_rowid='id',
  tokenize='unicode61 remove_diacritics 2');
INSERT INTO event_fts(event_fts, rank) VALUES ('secure-delete', 1);
"""

V3_EVENT_SQL = r"""
CREATE INDEX event_scope_ts ON event_row(scope_id, ts);
CREATE INDEX event_cwd ON event_row(cwd);
CREATE INDEX event_text_use ON event_row(text_id);
CREATE VIEW event AS SELECT e.id, e.source_id, e.line, e.part, e.byte_offset,
  e.line_sha256, e.seq, e.ts, e.role, e.kind, e.tag, e.scope_id, e.cwd,
  e.parent_event_id, e.flags, t.text, e.text_id
  FROM event_row e JOIN event_text t ON t.id = e.text_id;
CREATE TRIGGER event_ai AFTER INSERT ON event_row BEGIN
  INSERT INTO event_fts(rowid, text)
    SELECT new.id, text FROM event_text WHERE id = new.text_id; END;
CREATE TRIGGER event_ad AFTER DELETE ON event_row BEGIN
  INSERT INTO event_fts(event_fts, rowid, text)
    SELECT 'delete', old.id, text FROM event_text WHERE id = old.text_id;
  DELETE FROM event_text WHERE id = old.text_id
    AND NOT EXISTS (SELECT 1 FROM event_row WHERE text_id = old.text_id); END;
CREATE TRIGGER event_delete INSTEAD OF DELETE ON event BEGIN
  DELETE FROM event_row WHERE id = old.id; END;
CREATE TRIGGER event_immutable INSTEAD OF UPDATE ON event BEGIN
  SELECT RAISE(ABORT, 'event is immutable'); END;
CREATE TRIGGER event_row_immutable BEFORE UPDATE ON event_row BEGIN
  SELECT RAISE(ABORT, 'event is immutable'); END;
CREATE TRIGGER event_text_immutable BEFORE UPDATE ON event_text BEGIN
  SELECT RAISE(ABORT, 'event is immutable'); END;
CREATE TRIGGER source_line_ad AFTER DELETE ON source_line BEGIN
  DELETE FROM raw_line WHERE id = old.raw_id
    AND NOT EXISTS (SELECT 1 FROM source_line WHERE raw_id = old.raw_id); END;
"""

V3_STORE_META_SQL = r"""
CREATE TABLE store_meta (
  singleton INTEGER PRIMARY KEY NOT NULL CHECK(singleton=1),
  format TEXT NOT NULL CHECK(format='muninn-knowledge'),
  version INTEGER NOT NULL CHECK(version=3));
INSERT INTO store_meta VALUES (1,'muninn-knowledge',3);
"""

V3_SQL = (
    V3_SCOPE_SQL
    + V3_SOURCES_SQL
    + V3_TEXT_TABLES_SQL
    + V3_EVENT_FTS_SQL
    + V3_EVENT_SQL
    + V3_TOMBSTONE_SQL
    + V3_STORE_META_SQL
    + KNOWLEDGE_SQL
    + DECISION_SQL
)


def run_statements(conn: sqlite3.Connection, sql: str) -> None:
    """Run DDL one statement at a time, as the schema-3 runtime did.

    Args:
        conn: Connection with an open transaction.
        sql: Complete SQL statements.
    """
    statement = ""
    for text in sql.splitlines(keepends=True):
        statement += text
        if sqlite3.complete_statement(statement):
            conn.execute(statement)
            statement = ""


def make_v3_store(path: Path) -> None:
    """Create a private, empty schema-3 store at ``path``.

    Args:
        path: The database file. It must not exist yet.
    """
    store.ensure_private_dir(path.parent)
    fd = platform_io.open_private(path, os.O_CREAT | os.O_EXCL | os.O_RDWR)
    os.close(fd)
    raw = sqlite3.connect(path, isolation_level=None)
    with contextlib.closing(raw) as conn:
        conn.execute("BEGIN IMMEDIATE")
        run_statements(conn, V3_SQL)
        conn.execute("PRAGMA user_version=3")
        conn.execute("COMMIT")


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


def add_v3_scope(conn: sqlite3.Connection, key: str = "/repo") -> int:
    """Insert one git scope into a schema-3 store.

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


def add_v3_source(
    conn: sqlite3.Connection,
    thread_id: str,
    path: str,
    *,
    status: str = "active",
    stat: tuple[int, int, int] = (1, 1, 1),
    first: str = "h",
    cursor: tuple[int, int] = (0, 0),
) -> int:
    """Insert one primary Codex source of classifier 4 into the store.

    Args:
        conn: Connection from ``open_raw``.
        thread_id: Thread id, also the session root.
        path: Path under the sessions root.
        status: ``active`` or ``missing``.
        stat: The inode, size and mtime_ns of the file.
        first: The hash of line 1.
        cursor: The cursor bytes and the cursor line.

    Returns:
        The source id.
    """
    row = conn.execute(
        "INSERT INTO source(provider, thread_id, session_root,"
        " thread_class, class_reason, replay_mode, root, path,"
        " first_line_sha256, ino, size, mtime_ns, cursor_bytes,"
        " cursor_line, status, classifier_version, first_seen, last_seen)"
        " VALUES ('codex', ?, ?, 'primary', 'thread_source=user', 'none',"
        " 'codex-sessions', ?, ?, ?, ?, ?, ?, ?, ?, 4, 0, 0)",
        (thread_id, thread_id, path, first, *stat, *cursor, status),
    )
    assert row.lastrowid is not None
    return row.lastrowid


def add_v3_event(
    conn: sqlite3.Connection,
    owner: tuple[int, int],
    line: bytes,
    number: int,
    text: str,
    *,
    kind: str = "prompt",
    flags: int = 0,
) -> int:
    """Insert one event and its archived line into a schema-3 store.

    Args:
        conn: Connection from ``open_raw``.
        owner: The source id and the scope id.
        line: The transcript line bytes, without CR or LF.
        number: The 1-based line number.
        text: The stored event text.
        kind: The event kind.
        flags: The event flags.

    Returns:
        The event id.
    """
    source_id, scope_id = owner
    text_key = hashlib.sha256(b"muninn-text\x00" + text.encode()).hexdigest()
    conn.execute(
        "INSERT OR IGNORE INTO event_text(key, text) VALUES (?, ?)",
        (text_key, text),
    )
    line_key = hashlib.sha256(b"muninn-raw-line\x00" + line).hexdigest()
    conn.execute(
        "INSERT OR IGNORE INTO raw_line(key, body) VALUES (?, ?)",
        (line_key, zlib.compress(line)),
    )
    conn.execute(
        "INSERT INTO source_line(source_id, line, raw_id)"
        " SELECT ?, ?, id FROM raw_line WHERE key = ?",
        (source_id, number, line_key),
    )
    role = "assistant" if kind == "reply" else "user"
    cursor = conn.execute(
        "INSERT INTO event_row(source_id, line, part, byte_offset,"
        " line_sha256, seq, ts, role, kind, tag, scope_id, cwd,"
        " parent_event_id, flags, text_id)"
        " SELECT ?, ?, 1, 0, ?, ?, '2026-01-02T03:04:05.678Z', ?, ?, NULL,"
        " ?, '/repo', NULL, ?, id FROM event_text WHERE key = ?",
        (
            source_id,
            number,
            hashlib.sha256(line).hexdigest(),
            number,
            role,
            kind,
            scope_id,
            flags,
            text_key,
        ),
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid
