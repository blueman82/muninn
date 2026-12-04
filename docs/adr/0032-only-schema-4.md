# 0032: The code knows only schema 4

## Status

Accepted 2026-12-04 by the owner.

## Context

Earlier releases moved a schema 2 or schema 3 store to schema 4 at its first open. The installer copied the store first. Three test modules kept the frozen old layouts.
By 4 December 2026 the owner has two stores. The store on this computer uses schema 4, and a copy is kept. The other computer still holds a schema 3 store.

## Decision

- D1. `muninn/store_migrate.py`, `install/pre_upgrade.py` and the frozen schema 2 and schema 3 test fixtures are deleted.
- D2. `store.connect_rw` and `store.connect_ro` migrate nothing. They refuse a marked schema 2 or schema 3 store and leave its file unchanged.
- D3. The refusal text is `cutover_required. Install release cfd04b4 first, then install this release.` Any other store that is not schema 4 keeps the bare text `cutover_required`.
- D4. A schema 2 or schema 3 store must first install release `cfd04b4`, and only then a release with this change.
- D5. An upgrade makes no copy of the store. Old `muninn.sqlite.pre-upgrade-*` copies stay on a disk, and doctor, erase and uninstall still handle them.
- D6. `muninn rebuild` no longer accepts a marked schema 2 source.
- D7. The table `raw_backfill` and the ingest backfill stay. The table is part of the schema 4 layout.

## Consequences

- ADR 0011 still holds for the snapshot archives that exist. No upgrade moves a schema now, so no new snapshot is made.
- ADR 0028 no longer has a migration from schema 2. Its schema 4 layout stays the same.
- The schema 4 SQL text and the layout fingerprint do not change.

## Changed by ADR 0033

ADR 0033 changes D2 and D5. A reader or writer now upgrades a schema 4 store to schema 5, and the upgrade first writes a copy.
