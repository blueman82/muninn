"""Compose the schema 4 DDL and the schema 5 upgrade script."""

from __future__ import annotations

import sqlite3

from muninn.store_decision_schema import DECISION_SQL, DECISION_V4_SQL
from muninn.store_knowledge_schema import KNOWLEDGE_SQL, STORE_META_SQL

SCHEMA_VERSION = 5
# The schema that the upgrade starts from.
PRIOR_VERSION = 4

SCOPE_SQL = r"""
CREATE TABLE scope (id INTEGER PRIMARY KEY,
  key TEXT NOT NULL UNIQUE,  -- main-worktree realpath | bare cwd | 'global'
                             -- | 'loop:<id>' (kind 'dir')
  label TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('git','dir','global')));
"""

# Order matters: knowledge_ai/ad/au, recreated after a knowledge rebuild.

_SOURCES_SQL = r"""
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

_TOMBSTONE_SQL = r"""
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

# The store keeps each distinct event text and raw line once. A key is a
# labelled SHA-256 of the content.
TEXT_TABLES_SQL = r"""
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
    ('prompt','reply','tool_call','harness','delegation','tool_error',
     'tool_output','reasoning')),
  tag TEXT,                          -- harness tag or tool name
  scope_id INTEGER NOT NULL REFERENCES scope(id),
  cwd TEXT,                          -- exact cwd string in effect
  parent_event_id INTEGER,           -- tool_output -> its tool_call; no FK
  flags INTEGER NOT NULL DEFAULT 0,  -- 1 injected-block marker, 2 and 4
                                     -- old redacted and cut rows, 8 replay
  text_id INTEGER NOT NULL REFERENCES event_text(id),
  UNIQUE (source_id, line, part));
"""

# The full-text index is external-content over the event table.
EVENT_FTS_SQL = r"""
CREATE VIRTUAL TABLE event_fts USING fts5(text,
  content='event', content_rowid='id',
  tokenize='unicode61 remove_diacritics 2');
INSERT INTO event_fts(event_fts, rank) VALUES ('secure-delete', 1);
"""

# Readers keep the schema-2 relation ``event`` as a view. A text or a raw
# line goes away with the last row that refers to it.
EVENT_SQL = r"""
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

# A scrub record lets a later read of the same line or file scrub the same
# spans. It holds hashes and offsets, never the scrubbed text.
SCRUB_SQL = r"""
CREATE TABLE scrub_record (id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('line','file','candidate','decision')),
  subject TEXT NOT NULL,  -- line hash | file hash | candidate or decision id
  span_start INTEGER,     -- character offsets of a line or file span
  span_end INTEGER,
  digest TEXT,            -- candidate: digest of the scrubbed payload
  text_sha256 TEXT NOT NULL,
  created_at REAL NOT NULL);
CREATE INDEX scrub_record_subject ON scrub_record(kind, subject);
"""

SCHEMA_V4_SQL = (
    SCOPE_SQL
    + _SOURCES_SQL
    + TEXT_TABLES_SQL
    + EVENT_FTS_SQL
    + EVENT_SQL
    + _TOMBSTONE_SQL
    + STORE_META_SQL
    + KNOWLEDGE_SQL
    + DECISION_SQL
    + SCRUB_SQL
    + DECISION_V4_SQL
)


def execute_script(conn: sqlite3.Connection, sql: str) -> None:
    """Run DDL one statement at a time inside the caller's transaction.

    ``executescript`` commits a pending transaction first, so it cannot
    keep a check, the DDL and the format marker in one transaction.

    Args:
        conn: Writer connection with an open transaction.
        sql: Complete SQL statements.
    """
    statement = ""
    for line in sql.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            conn.execute(statement)
            statement = ""


# Schema 5 adds the origin of each item. The columns come after the schema 4
# columns, and each has the default ``local``. The ``source`` table is built
# again because its two unique keys now start with the origin.
UPGRADE_V5_SQL = r"""
CREATE TABLE source_v5 (id INTEGER PRIMARY KEY,
  provider TEXT NOT NULL CHECK (provider IN ('codex','claude','cursor')),
  thread_id TEXT NOT NULL,
  session_root TEXT NOT NULL,
  parent_thread_id TEXT, forked_from_id TEXT,
  thread_class TEXT NOT NULL
    CHECK (thread_class IN ('primary','subagent','reviewer','other')),
  class_reason TEXT NOT NULL,
  replay_mode TEXT NOT NULL CHECK (replay_mode IN
    ('none','ordinal','history_base','content_prefix','unverified')),
  replay_before INTEGER,
  root TEXT NOT NULL
    CHECK (root IN ('codex-sessions','codex-archived','claude-projects',
                    'cursor-imports')),
  path TEXT NOT NULL,
  first_line_sha256 TEXT NOT NULL, ino INTEGER NOT NULL,
  size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
  cursor_bytes INTEGER NOT NULL DEFAULT 0,
  cursor_line INTEGER NOT NULL DEFAULT 0,
  anchor_offset INTEGER, anchor_sha256 TEXT,
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','missing')),
  skipped_lines INTEGER NOT NULL DEFAULT 0,
  classifier_version INTEGER NOT NULL,
  first_seen REAL NOT NULL, last_seen REAL NOT NULL,
  parse_state TEXT,
  origin TEXT NOT NULL DEFAULT 'local',
  UNIQUE (origin, provider, thread_id), UNIQUE (origin, root, path));
INSERT INTO source_v5 (id, provider, thread_id, session_root,
  parent_thread_id, forked_from_id, thread_class, class_reason, replay_mode,
  replay_before, root, path, first_line_sha256, ino, size, mtime_ns,
  cursor_bytes, cursor_line, anchor_offset, anchor_sha256, status,
  skipped_lines, classifier_version, first_seen, last_seen, parse_state)
  SELECT id, provider, thread_id, session_root, parent_thread_id,
  forked_from_id, thread_class, class_reason, replay_mode, replay_before,
  root, path, first_line_sha256, ino, size, mtime_ns, cursor_bytes,
  cursor_line, anchor_offset, anchor_sha256, status, skipped_lines,
  classifier_version, first_seen, last_seen, parse_state FROM source;
DROP TABLE source;
ALTER TABLE source_v5 RENAME TO source;
CREATE INDEX source_session ON source(origin, provider, session_root);
ALTER TABLE tombstone ADD COLUMN origin TEXT NOT NULL DEFAULT 'local';
ALTER TABLE scrub_record ADD COLUMN origin TEXT NOT NULL DEFAULT 'local';
-- The row 'local' holds the id of this store. A knowledge id of imported
-- data ends with @ORIGIN, so knowledge needs no origin column.
CREATE TABLE origin (id TEXT PRIMARY KEY NOT NULL, label TEXT NOT NULL,
  store_id TEXT);
INSERT INTO origin VALUES ('local', 'local', lower(hex(randomblob(16))));
DROP TABLE store_meta;
CREATE TABLE store_meta (
  singleton INTEGER PRIMARY KEY NOT NULL CHECK(singleton=1),
  format TEXT NOT NULL CHECK(format='muninn-knowledge'),
  version INTEGER NOT NULL CHECK(version=5));
INSERT INTO store_meta VALUES (1,'muninn-knowledge',5);
"""

# A new store gets the schema 4 DDL and then the same upgrade as an old store.
SCHEMA_SQL = SCHEMA_V4_SQL + UPGRADE_V5_SQL
