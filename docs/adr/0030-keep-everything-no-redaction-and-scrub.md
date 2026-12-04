# 0030: Keep all text, no redaction, and `muninn scrub`

## Status

Accepted 2026-12-03 by the owner.
It changes ADR 0028 and ADR 0029 where they skip lines with a secret.
ADR 0004 holds. Logs hold no transcript text.

## Context

Muninn cut tool output and long text. It also redacted spans that looked like a secret.
The cuts and the redaction hid words that a person needed later.
Redaction missed some secrets.

## Decision

- Muninn keeps each text in full. It has no redaction and no `64 KiB` cut.
- The flags 2 and 4 stay only for rows that older stores hold.
- A tool result is an event of type `tool_output`. Its tag is the tool name.
- Reasoning is an event of type `reasoning`.
- Codex developer messages and Claude records of an added file are `harness` events.
- A fork replays the history of its parent. Muninn keeps that copy with flag 8.
- `search` and the hooks skip a copy with flag 8. A citation cannot name it.
- An image becomes the line `[image]`. The image data stays out of the store.
- A Claude preview of a long result names a file in the folder `tool-results`.
- `ingest` reads that regular file and keeps its full text.
- The raw line archive keeps each line, also a line with a secret.
- `muninn search` lists up to five `tool_output_hits` apart from the other hits.
- A search with `--kind` has none.
- The file `tool-output.off` turns off new `tool_output` events.
- `muninn tool-output on|off|status` sets it. The installer asks one question.
- `muninn scrub TEXT` is a dry run. `--yes` changes TEXT to `[scrubbed]`.
- It changes event texts, archived lines, knowledge, learning and decision rows.
- A `scrub` record keeps a line hash, offsets and the SHA-256 of TEXT. It does not keep TEXT.
- A new read of the same line or saved file changes the same spans.
- Transcripts and saved files do not change.
- Schema 4 adds the new types and the table `scrub_record`.
- The first writer open migrates a schema 2 or schema 3 store.
- The installer copies such a store to `muninn.sqlite.pre-upgrade-<12 hex>`.

## Consequences

- The store holds the secrets that a transcript holds. Its file keeps mode 0600.
- `erase` removes events. `scrub` keeps the events and changes only TEXT.
- The `scrub` answer lists the older copies in `aside_files`. It cannot change them.
- The store grows. The numbers below come from a copy of the owner store.
  The copy was a schema 3 store of 4.5 GB with 300,851 events.

## Measured cost

- Migration from schema 3 to schema 4 took 1 second.
- The first ingest did not finish in 20 minutes on the copy.
- In that time the store grew from 4.5 GB to 7.6 GB and kept growing.
- Peak disk use reached 12.0 GB, with the store, one pre-upgrade copy and
  the journal. The final peak is not known.
- The first ingest reads each active source again. Plan for a long first run
  and for the free disk space that the growth needs.
