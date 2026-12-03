# 0029: Plain hash keys, no tombstone key

## Status

Accepted 2026-12-03 by the owner.
It supersedes ADR 0012 for the key.

## Context

ADR 0012 made content tombstones HMAC tags with a secret file `tombstone.key`.
A lost or damaged key stopped `ingest`, `rebuild` and `erase`.
The owner decided that Muninn has no secret key.

## Decision

- A content tag is `ev2:` plus the hex SHA-256 of the UTF-8 text `role`, a newline and `text`.
  This is `tombstones.role_digest(role, text).hex()` with the prefix.
  The prefix `ev2:` stays, so the journal format stays valid.
- The keys of `event_text` and `raw_line` are plain SHA-256 hashes with a label (ADR 0028).
- Muninn does not read, make or delete a file `tombstone.key`.
  A file of that name in a data home stops no command.
- The module `tombstone_key` is gone. `doctor` has no check `tombstone_key`.
  No command answers with the error `tombstone_key`. Exit code 4 stays for a hot journal and an unavailable store.
- The rules of ADR 0012 for forks stay.
  Ingest drops a tagged text only in the replayed prefix of a fork.
  `erase_family` extends an erase across the fork family by the same rule.

## Consequences

- A person who has the journal can test a guess of a short erased text against its tag.
  The journal is a private file of mode 0600 in the data home.
- An old HMAC tag stays as a row. It matches no new tag.
  No store of the owner holds such a tag.
- Backups need no key file.

ADR 0030 adds `muninn scrub`. It keeps plain SHA-256 hashes of the scrubbed text in its records.
