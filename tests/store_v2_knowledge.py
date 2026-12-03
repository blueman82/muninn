"""Frozen schema-2 DDL of the knowledge, review and decision tables.

``tests.store_v2_support`` joins this text to the transcript tables. Do
not edit it. Each store that it makes must keep a schema-2 fingerprint.
"""

from __future__ import annotations

_V2_STATE_SQL = """
CREATE TABLE IF NOT EXISTS learning_setup (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1),
 mode TEXT NOT NULL CHECK(mode IN ('now','all')),
 project_id TEXT, selected_at REAL NOT NULL, scan_digest TEXT);
"""

V2_KNOWLEDGE_SQL = r"""
CREATE TABLE store_meta (
  singleton INTEGER PRIMARY KEY NOT NULL CHECK(singleton=1),
  format TEXT NOT NULL CHECK(format='muninn-knowledge'),
  version INTEGER NOT NULL CHECK(version=2));
INSERT INTO store_meta VALUES (1,'muninn-knowledge',2);
CREATE TABLE review_control (
  singleton INTEGER PRIMARY KEY NOT NULL CHECK(singleton=1),
  generation INTEGER NOT NULL CHECK(generation>=0),
  admission INTEGER NOT NULL CHECK(admission IN (0,1)),
  policy_json TEXT CHECK(policy_json IS NULL OR json_valid(policy_json)),
  policy_digest TEXT, activated_at REAL);
INSERT INTO review_control VALUES (1,0,0,NULL,NULL,NULL);
CREATE TABLE review_source (
  provider TEXT NOT NULL, thread_id TEXT NOT NULL,
  activation_line INTEGER NOT NULL CHECK(activation_line>=0),
  examined_line INTEGER NOT NULL CHECK(examined_line>=0),
  eligible_line INTEGER NOT NULL CHECK(eligible_line>=0),
  completed_line INTEGER NOT NULL CHECK(completed_line>=0),
  boundary_hash TEXT, updated_at REAL NOT NULL,
  PRIMARY KEY(provider,thread_id));
CREATE TABLE review_request (
  id TEXT PRIMARY KEY NOT NULL, duplicate_key TEXT NOT NULL UNIQUE,
  provider TEXT NOT NULL, thread_id TEXT NOT NULL,
  session_root TEXT NOT NULL,
  from_line INTEGER NOT NULL CHECK(from_line>0),
  through_line INTEGER NOT NULL CHECK(through_line>=from_line),
  boundary_hash TEXT NOT NULL,
  scope_json TEXT NOT NULL CHECK(json_valid(scope_json)),
  policy_json TEXT NOT NULL CHECK(json_valid(policy_json)),
  policy_digest TEXT NOT NULL, trigger TEXT NOT NULL,
  origin TEXT NOT NULL CHECK(origin IN ('review','proposal')),
  state TEXT NOT NULL CHECK(state IN
    ('pending','running','waiting','completed','failed','cancelled')),
  current_attempt_id TEXT, created_at REAL NOT NULL,
  retry_at REAL, cancel_code TEXT,
  candidate_id TEXT, decision_revision INTEGER,
  CHECK((candidate_id IS NULL AND decision_revision IS NULL) OR
    (candidate_id IS NOT NULL AND decision_revision IS NOT NULL
      AND typeof(decision_revision)='integer' AND decision_revision>0)),
  FOREIGN KEY(candidate_id,decision_revision)
    REFERENCES memory_decision(candidate_id,accepted_revision),
  UNIQUE(candidate_id,decision_revision));
CREATE UNIQUE INDEX review_request_ordinary ON review_request(
  provider,thread_id,from_line,through_line,boundary_hash,scope_json,policy_digest)
  WHERE candidate_id IS NULL;
CREATE TRIGGER review_request_policy_immutable
  BEFORE UPDATE OF policy_json,policy_digest ON review_request
  WHEN new.policy_json IS NOT old.policy_json
    OR new.policy_digest IS NOT old.policy_digest BEGIN
  SELECT RAISE(ABORT, 'review policy is immutable'); END;
CREATE INDEX review_request_ready
  ON review_request(state,retry_at,created_at);
CREATE INDEX review_request_source
  ON review_request(provider,thread_id,from_line,through_line);
CREATE TABLE review_attempt (
  id TEXT PRIMARY KEY NOT NULL,
  request_id TEXT NOT NULL REFERENCES review_request(id),
  generation INTEGER NOT NULL,
  requested_json TEXT
    CHECK(requested_json IS NULL OR json_valid(requested_json)),
  observed_json TEXT NOT NULL CHECK(json_valid(observed_json)),
  started_at REAL NOT NULL, progress_at REAL NOT NULL,
  ended_at REAL, outcome TEXT, error_code TEXT,
  usage_json TEXT CHECK(usage_json IS NULL OR json_valid(usage_json)));
CREATE INDEX review_attempt_request
  ON review_attempt(request_id,started_at);
CREATE TABLE review_call (
  attempt_id TEXT NOT NULL REFERENCES review_attempt(id),
  round_index INTEGER NOT NULL CHECK(round_index>0),
  budget_account_id TEXT NOT NULL, policy_digest TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN
    ('reserved','launched','completed','unknown')),
  reserved_at REAL NOT NULL, launched_at REAL, ended_at REAL,
  requested_json TEXT NOT NULL CHECK(json_valid(requested_json)),
  observed_json TEXT NOT NULL CHECK(json_valid(observed_json)),
  usage_json TEXT CHECK(usage_json IS NULL OR json_valid(usage_json)),
  cost_reservation_decimal TEXT, currency TEXT,
  process_identity_json TEXT CHECK(process_identity_json IS NULL
    OR json_valid(process_identity_json)),
  outcome TEXT, PRIMARY KEY(attempt_id,round_index));
CREATE INDEX review_call_budget
  ON review_call(budget_account_id,policy_digest,reserved_at);
CREATE TABLE review_evidence (
  id TEXT PRIMARY KEY NOT NULL,
  provider TEXT NOT NULL, thread_id TEXT NOT NULL,
  session_root TEXT NOT NULL,
  line INTEGER NOT NULL CHECK(line>0),
  part INTEGER NOT NULL CHECK(part>0),
  line_sha256 TEXT NOT NULL, source_version TEXT NOT NULL,
  projection_version TEXT NOT NULL,
  original_locator_json TEXT NOT NULL CHECK(json_valid(original_locator_json)),
  selector_json TEXT NOT NULL CHECK(json_valid(selector_json)),
  selector_digest TEXT NOT NULL, evidence_type TEXT NOT NULL,
  authority TEXT NOT NULL,
  scope_json TEXT NOT NULL CHECK(json_valid(scope_json)),
  excerpt TEXT,
  state TEXT NOT NULL CHECK(state IN ('live','changed','erased')),
  selected_at REAL NOT NULL,
  UNIQUE(provider,thread_id,line,part,line_sha256,
    projection_version,selector_digest));
CREATE INDEX review_evidence_source
  ON review_evidence(provider,thread_id,line,part);
CREATE TABLE review_input (
  request_id TEXT NOT NULL REFERENCES review_request(id) ON DELETE CASCADE,
  evidence_id TEXT NOT NULL REFERENCES review_evidence(id),
  PRIMARY KEY(request_id,evidence_id));
CREATE INDEX review_input_evidence ON review_input(evidence_id,request_id);
CREATE TABLE knowledge (
  id TEXT PRIMARY KEY NOT NULL, current_revision INTEGER NOT NULL,
  state TEXT NOT NULL CHECK(state IN
    ('active','withheld','retracted','erased')),
  retracted_at REAL, retracted_reason TEXT);
CREATE TABLE knowledge_version (
  knowledge_id TEXT NOT NULL REFERENCES knowledge(id),
  revision INTEGER NOT NULL,
  request_id TEXT NOT NULL REFERENCES review_request(id),
  form TEXT NOT NULL CHECK(form IN ('note','guide')),
  kind TEXT NOT NULL CHECK(kind IN
    ('decision','fact','preference','procedure','lesson','constraint')),
  scope_json TEXT NOT NULL CHECK(json_valid(scope_json)),
  content_json TEXT CHECK(content_json IS NULL OR json_valid(content_json)),
  reason TEXT,
  origin TEXT NOT NULL CHECK(origin IN ('review','proposal')),
  expiry_json TEXT CHECK(expiry_json IS NULL OR json_valid(expiry_json)),
  created_at REAL NOT NULL, erased_at REAL,
  PRIMARY KEY(knowledge_id,revision));
CREATE INDEX knowledge_version_request ON knowledge_version(request_id);
CREATE TABLE knowledge_claim (
  knowledge_id TEXT NOT NULL, revision INTEGER NOT NULL,
  claim_key TEXT NOT NULL, text TEXT,
  dependency_keys_json TEXT NOT NULL CHECK(json_valid(dependency_keys_json)),
  state TEXT NOT NULL CHECK(state IN ('live','withheld','erased')),
  PRIMARY KEY(knowledge_id,revision,claim_key),
  FOREIGN KEY(knowledge_id,revision)
    REFERENCES knowledge_version(knowledge_id,revision));
CREATE TABLE knowledge_support (
  knowledge_id TEXT NOT NULL, revision INTEGER NOT NULL,
  claim_key TEXT NOT NULL,
  evidence_id TEXT NOT NULL REFERENCES review_evidence(id),
  PRIMARY KEY(knowledge_id,revision,claim_key,evidence_id),
  FOREIGN KEY(knowledge_id,revision,claim_key)
    REFERENCES knowledge_claim(knowledge_id,revision,claim_key)
    ON DELETE CASCADE);
CREATE INDEX knowledge_support_evidence ON knowledge_support(evidence_id);
CREATE TABLE unresolved (
  id TEXT PRIMARY KEY NOT NULL,
  request_id TEXT NOT NULL REFERENCES review_request(id),
  item_json TEXT CHECK(item_json IS NULL OR json_valid(item_json)),
  affected_json TEXT NOT NULL CHECK(json_valid(affected_json)),
  support_json TEXT NOT NULL CHECK(json_valid(support_json)),
  created_at REAL NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('open','resolved','erased')));
CREATE INDEX unresolved_request ON unresolved(request_id,state);
CREATE TABLE review_receipt (
  request_id TEXT PRIMARY KEY NOT NULL REFERENCES review_request(id),
  attempt_id TEXT NOT NULL UNIQUE REFERENCES review_attempt(id),
  applied_json TEXT NOT NULL CHECK(json_valid(applied_json)),
  unresolved_json TEXT NOT NULL CHECK(json_valid(unresolved_json)),
  committed_at REAL NOT NULL,
  outcome TEXT NOT NULL CHECK(outcome IN
    ('completed','completed_unresolved','no_change')),
  no_change_reason TEXT);
CREATE VIRTUAL TABLE knowledge_fts USING fts5(
  knowledge_id UNINDEXED, revision UNINDEXED, text);
INSERT INTO knowledge_fts(knowledge_fts, rank) VALUES ('secure-delete', 1);
""" + _V2_STATE_SQL

V2_DECISION_SQL = r"""
CREATE TABLE memory_candidate (
  id TEXT PRIMARY KEY NOT NULL,
  request_id TEXT NOT NULL REFERENCES review_request(id),
  payload_json TEXT CHECK(payload_json IS NULL OR json_valid(payload_json)),
  digest TEXT NOT NULL,
  normalization_version INTEGER NOT NULL CHECK(normalization_version=1),
  enrichment_version INTEGER NOT NULL CHECK(enrichment_version=1),
  origin_unresolved_id TEXT REFERENCES unresolved(id),
  state TEXT NOT NULL CHECK(state IN
    ('waiting_verification','approved_pending','saved','rejected','blocked',
     'superseded','erased')),
  revision INTEGER NOT NULL DEFAULT 0
    CHECK(typeof(revision)='integer' AND revision>=0),
  active_decision_id TEXT REFERENCES memory_decision(id),
  application_request_id TEXT REFERENCES review_request(id),
  derived_digest TEXT, code TEXT, created_at REAL NOT NULL,
  UNIQUE(id,digest),
  CHECK((state='erased' AND payload_json IS NULL) OR
    (state!='erased' AND payload_json IS NOT NULL)));
CREATE INDEX memory_candidate_request ON memory_candidate(request_id);
CREATE INDEX memory_candidate_unresolved
  ON memory_candidate(origin_unresolved_id);
CREATE TRIGGER memory_candidate_immutable BEFORE UPDATE ON memory_candidate
  WHEN new.id IS NOT old.id OR new.request_id IS NOT old.request_id
    OR new.digest IS NOT old.digest
    OR new.normalization_version IS NOT old.normalization_version
    OR new.enrichment_version IS NOT old.enrichment_version
    OR new.origin_unresolved_id IS NOT old.origin_unresolved_id
    OR new.created_at IS NOT old.created_at
    OR (new.payload_json IS NOT old.payload_json AND
      NOT(old.payload_json IS NOT NULL AND new.payload_json IS NULL
        AND new.state='erased'))
    OR new.revision<old.revision
    OR (old.state='erased' AND new.state!='erased') BEGIN
  SELECT RAISE(ABORT, 'memory candidate is immutable'); END;
CREATE TABLE memory_decision (
  id TEXT PRIMARY KEY NOT NULL,
  candidate_id TEXT NOT NULL REFERENCES memory_candidate(id),
  candidate_digest TEXT NOT NULL, intent_key TEXT NOT NULL UNIQUE,
  action TEXT NOT NULL CHECK(action IN ('approve','reject','edit')),
  replacement_candidate_id TEXT REFERENCES memory_candidate(id),
  locator_json TEXT CHECK(locator_json IS NULL OR json_valid(locator_json)),
  submitted_at REAL NOT NULL,
  state TEXT NOT NULL CHECK(state IN
    ('waiting_verification','verified','blocked','erased')),
  accepted_revision INTEGER CHECK(accepted_revision IS NULL OR
    (typeof(accepted_revision)='integer' AND accepted_revision>0)),
  owner_evidence_id TEXT REFERENCES review_evidence(id),
  display_evidence_id TEXT REFERENCES review_evidence(id),
  accepted_at REAL, code TEXT,
  UNIQUE(candidate_id,accepted_revision),
  FOREIGN KEY(candidate_id,candidate_digest)
    REFERENCES memory_candidate(id,digest),
  CHECK(accepted_revision IS NULL OR
    (accepted_at IS NOT NULL AND (state='erased' OR
      (state='verified' AND owner_evidence_id IS NOT NULL
        AND display_evidence_id IS NOT NULL)))),
  CHECK(accepted_revision IS NOT NULL OR
    (owner_evidence_id IS NULL AND display_evidence_id IS NULL
      AND accepted_at IS NULL)),
  CHECK(state!='erased' OR (locator_json IS NULL
    AND owner_evidence_id IS NULL AND display_evidence_id IS NULL)));
CREATE INDEX memory_decision_candidate ON memory_decision(candidate_id);
CREATE TRIGGER memory_decision_immutable BEFORE UPDATE ON memory_decision
  WHEN new.id IS NOT old.id OR new.candidate_id IS NOT old.candidate_id
    OR new.candidate_digest IS NOT old.candidate_digest
    OR new.intent_key IS NOT old.intent_key OR new.action IS NOT old.action
    OR new.replacement_candidate_id IS NOT old.replacement_candidate_id
    OR new.submitted_at IS NOT old.submitted_at
    OR (new.locator_json IS NOT old.locator_json AND
      NOT(new.locator_json IS NULL AND new.state='erased'))
    OR (old.accepted_revision IS NOT NULL AND
      (new.accepted_revision IS NOT old.accepted_revision
        OR new.accepted_at IS NOT old.accepted_at
        OR (new.owner_evidence_id IS NOT old.owner_evidence_id AND
          NOT(new.owner_evidence_id IS NULL AND new.state='erased'))
        OR (new.display_evidence_id IS NOT old.display_evidence_id AND
          NOT(new.display_evidence_id IS NULL AND new.state='erased'))
        OR new.state NOT IN ('verified','erased')))
    OR (old.state='erased' AND new.state!='erased') BEGIN
  SELECT RAISE(ABORT, 'memory decision is immutable'); END;
CREATE TRIGGER memory_decision_history BEFORE DELETE ON memory_decision
  WHEN old.accepted_revision IS NOT NULL BEGIN
  SELECT RAISE(ABORT, 'memory decision history is immutable'); END;
CREATE TABLE memory_candidate_support (
  candidate_id TEXT NOT NULL REFERENCES memory_candidate(id),
  evidence_id TEXT NOT NULL REFERENCES review_evidence(id),
  role TEXT NOT NULL CHECK(role IN ('original','display','owner')),
  PRIMARY KEY(candidate_id,evidence_id,role));
CREATE INDEX memory_candidate_support_evidence
  ON memory_candidate_support(evidence_id);
CREATE TRIGGER review_request_application_immutable
  BEFORE UPDATE OF candidate_id,decision_revision ON review_request
  WHEN new.candidate_id IS NOT old.candidate_id
    OR new.decision_revision IS NOT old.decision_revision BEGIN
  SELECT RAISE(ABORT, 'review application is immutable'); END;
CREATE TRIGGER review_request_application_accepted
  BEFORE INSERT ON review_request
  WHEN new.candidate_id IS NOT NULL AND NOT EXISTS(
    SELECT 1 FROM memory_decision d WHERE d.candidate_id=new.candidate_id
      AND d.accepted_revision=new.decision_revision
      AND d.action='approve') BEGIN
  SELECT RAISE(ABORT, 'review application needs accepted approval'); END;
"""
