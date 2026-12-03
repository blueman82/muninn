# 0028: Text store and raw line archive

## Status

Accepted 2026-12-03 by the owner.
It is the first of three steps that make Muninn keep all transcript content.

## Context

In schema 2, each event held its own copy of its text.
Muninn dropped the fields of a transcript line that it did not parse, for example `toolUseResult`.
`open --raw` read the transcript file, so it failed when the file was gone.

## Decision

- **Schema 3.** `SCHEMA_VERSION` is 3. The marker row in `store_meta` also says 3.
- **One stored copy of each text.** The table `event_text` has the columns `id`, `key` and `text`.
  It has one row for each distinct event text.
- **Events.** The table `event_row` holds the event columns of schema 2 and `text_id`.
  `text_id` refers to the text in `event_text`.
- **Readers.** The view `event` gives each schema-2 column, `text` included, and `text_id`.
  Readers do not change. The full-text index `event_fts` keeps its schema-2 definition.
- **Raw line archive.** The table `raw_line` has the columns `id`, `key` and `body`.
  `body` is the `zlib` data of the line bytes, without CR or LF.
  Each distinct line has one row.
  The table `source_line` links each source line to its archived line.
- **Plain hash keys.** Each key is a hex SHA-256 with no secret key (ADR 0029).
  A text key hashes `muninn-text\x00` and the UTF-8 text.
  A raw line key hashes `muninn-raw-line\x00` and the line bytes.
  The labels keep the two kinds of key apart. Two stores give the same key for the same content.
- **Secrets.** Ingest does not archive a line in which redaction finds a secret.
  Event text keeps its redaction until a later step changes it.
- **No index for data blobs.** Image data, base64 data and encrypted reasoning stay only in the archive.
  The full-text index holds only event text.
- **Shared rows.** A trigger removes a text when its last event goes.
  A trigger removes an archived line when its last source line goes.
- **Erase.** `erase --match` also looks in the archived lines, also for the text in escaped JSON form.
  A line that matches only there gets a line tombstone, and erase removes its archived copy.
  The scan for remaining text also reads `event_text` and the decompressed archive.
- **Migration.** The first writer open (`store.connect_rw`) migrates a schema-2 store in one transaction.
  It accepts only a known schema-2 layout. It needs no key.
  It keeps each id, source, scope, tombstone and knowledge row. It reads no transcript.
  Readers keep refusing a schema-2 store with `cutover_required`.
- **Backfill.** The migration marks each active source in `raw_backfill`.
  The next ingest pass archives the old lines of such a source up to its cursor.
  It does this only after the usual checks of the first line hash and the anchor.
  It skips lines with a line tombstone, lines with a secret and lines whose hash differs from their events.
- **Installer copy.** Before the migration, the installer copies a schema-2 store to `muninn.sqlite.pre-upgrade-<first 12 hex of the commit>` (ADR 0011).
  The copy has mode 0600. It must pass `quick_check` and have the same event count.
  The copy stays after a good upgrade.

## Consequences

- `open --raw` gives the archived line, also when the transcript is gone.
- The archive keeps each field of a line, also fields that Muninn does not parse.
- `stats` shows `distinct_texts` and `raw_lines`. These are counts only.
- No command makes, reads or needs a file `tombstone.key`.
- A rebuild copies the texts and the archive, so archived lines of missing sources stay.

ADR 0030 changes the rule on lines with a secret. The archive keeps each line.
