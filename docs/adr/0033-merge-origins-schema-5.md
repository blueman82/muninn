# 0033: Merge the store of a different person, with schema 5

## Status

Accepted 2026-12-04.

## Context

A colleague imports an external Muninn database and keeps it next to their own database. A search then finds data from the two databases.
ADR 0031 let import replace only an empty store. ADR 0032 made no copy before an upgrade.
A merge needs to know which person made each row. That needs a new column, so it needs a new schema.

## Decision

- D1. The store gets schema 5. Each source, event, knowledge entry, tombstone and scrub record has an origin.
- D2. The code keeps the schema 4 DDL as `store_schema.SCHEMA_V4_SQL`. A new store gets this DDL and then the same upgrade step as an old store. Thus the two layouts are equal.
- D3. No manual step. The first writer upgrades a schema 4 store in one transaction. A reader takes the writer lock with no wait and does the same upgrade, as `heal_hot_journal` does. A busy lock or a read-only sandbox gives exit 4. Each upgrade first writes the copy of D21.
- D4. This changes ADR 0032 D2, ADR 0032 D5 and ADR 0031 (import does not merge).
- D5. Each store has a random store id of 32 lowercase hex characters. A plain import keeps the store id of the bundle, because the person is the same.
- D6. The origin id of a bundle is the first 12 characters of its store id. A bundle of an older release has no store id. Its origin id is then the first 12 hex characters of the SHA-256 of the manifest `home`.
- D7. `muninn export --label TEXT` writes a label into the manifest. The default label is the name of the home folder. `import --merge --label TEXT` replaces the label of that origin. The local origin has the id and the label `local`.
- D8. A ref, a session id or a knowledge id of imported data ends with `@ORIGIN`. A ref with no `@` names only local data.
- D9. SessionStart and `know context` show no imported knowledge, also not with its origin. UserPromptSubmit stays as ADR 0027 says. It adds no memory text.
- D10. Learning never uses an imported event. `learn request` for an imported session gives the error `source_not_local`.
- D11. Each tombstone has one origin. It blocks and removes only the events of that origin. A local erase writes each tombstone with the origin of the item that it removes.
- D12. The merge keeps the scrub records of the bundle with their origin. A local scrub acts on all origins. The merge never replaces a line that the store already has. Thus a scrubbed text stays scrubbed.
- D13. The merge maps each scope of the bundle in this order. First, a local git scope with the same remote URL of `origin`. Second, a local scope at the same path under the local home folder. Third, a local scope with the same key. Otherwise the scope stays with its own key, and the merge adds an alias row for the path under the local home folder.
- D14. Two remote URLs are the same after the merge removes spaces, a last `/` and a last `.git`, and makes them lowercase.
- D15. The merge makes no copy of the store. It is one SQLite transaction, so an error changes nothing. The docs tell the person to run `muninn export` first as a copy.
- D16. The merge copies the bundle store to a private temp file in the data home. It upgrades that copy and removes it at the end, also after an error. The bundle files do not change.
- D17. A merge does not read or change any settings file. The local tool output switch does not filter the merge.
- D18. The other origins in a bundle keep their ids and labels. The merge skips each row of the bundle whose origin is the local store.
- D19. `erase --origin ID --yes` removes all data of one origin. This includes its tombstones, its journal entries and its scrub records. A later merge of that origin adds the data again.
- D20. A merge into a fresh or missing store also works.
- D21. Before it upgrades a schema 4 store in place, the code copies it with the SQLite backup API. The copy is `muninn.sqlite.pre-upgrade-schema4` in the data home, with mode 0600. The code checks that the copy has `user_version` 4 and passes `integrity_check`. If the copy fails, the store does not change, and the command exits 4. The code never replaces a file or a folder that already has the name of the copy. Then the copy fails.
- D22. The copy stays until the person removes it. Doctor warns with `upgrade_snapshot`, and erase and uninstall handle it as before. For a rollback, the person stops Muninn and puts the copy in the place of `muninn.sqlite`. Thus ADR 0011 holds for this upgrade, and ADR 0032 D5 no longer holds.
- D23. A bundle holds the tombstone hashes of the person who made it. The merge keeps them. The privacy text of the docs tells this.
- D24. The installer step `prepare_current` already holds the writer lock. It upgrades a schema 4 store in place under that lock. It takes no second lock, so it does not wait on itself. It does not fail with `cutover_required`. It writes the copy of D21 first. If the copy fails, the store stays at schema 4, and the step fails with `StepFailedError`.
- D25. Each new origin column has the default `local`. Thus an insert with no origin gives local data. The upgrade keeps each schema 4 column of a table at its place. New columns come after them. The `store_meta` row and `user_version` give the new schema version.
- D26. A step after `prepare_store` can fail. Then the rollback keeps the upgraded store. It keeps the rule of the current code for a changed store. It stops the service, sets `recovery_required` and links no release again. Its problem list also names the file of the D21 copy. The rollback and `undo_store` never restore, change or remove that copy. For a return to schema 4, the person follows D22 by hand.
- D27. A hook on a schema 4 store with a held writer lock exits 0 and prints a JSON object. It does not upgrade the store and writes no copy.

## Consequences

- ADR 0011 holds again for the upgrade from schema 4 to schema 5.
- ADR 0031 D2 changes. Import with `--merge` adds data. Import with no flag works as before.
- ADR 0032 D2 changes. A reader or writer upgrades a schema 4 store. A schema 2 or schema 3 store is still refused.
- ADR 0032 D5 changes. This upgrade makes a copy.
- An export holds full tool output with no redaction, and the tombstone hashes of erased items.
