# 0031: Move the store with an export bundle

## Status

Accepted 2026-12-04 by the owner.

## Context

The owner moves the store to a different computer. That computer has no provider transcripts and may have another home folder.
Muninn had no command for this. Knowledge needed a live transcript, and `open --raw` needed the transcript line.

## Decision

- D1. The bundle is one folder. It holds `manifest.json` and copies of the data files. It is not one archive file.
- D2. Import does not merge. It replaces only a store that holds no owner data.
- D3. The home folder can change. Import then adds `scope_path` rows with method `alias`. Project folders under the new home use the old scopes.
- D4. Knowledge stays current when its transcript is missing. The store must still hold the cited line with the same line hash. This rule also holds on the first computer.
- D5. The bundle holds the store, `tombstones.jsonl` and the setting files. It holds no log, `status.json`, `writer.lock` or kept store copy.
- D6. Export does not refuse lines that the raw line archive does not hold yet. It reports their count as `raw_backfill`.
- D7. Import accepts only known file names in the manifest. It checks the SHA-256 of each file.
- D8. On the new computer, the owner first runs `bin/muninn-install`. Then the owner runs `muninn import`. The installer does not change. Import replaces the empty store of the fresh install.
- D9. The setting files of the bundle replace the setting files of the new computer.
- D10. A busy writer lock gives exit 3 with `error: busy`, as for the other writer commands.

## Consequences

- Export and import copy the store with the SQLite backup API under the writer lock.
- Answers and call logs hold counts and codes only.
- A copy of an erased transcript cannot bring erased lines back, because the tombstones move with the store.

## Changed by ADR 0033

Import no longer only refuses to merge. `muninn import DIR --merge` adds the data of a bundle. D2 holds for import with no `--merge`.
