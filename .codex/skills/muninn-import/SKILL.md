---
name: muninn-import
description: Read a bundle from `muninn export` with `muninn import`, or add it to the store with `--merge`. Use when the user moves muninn memory to a new computer or merges the memory of a different person.
allow_implicit_invocation: false
---

# muninn import

    muninn import DIR --pretty
    muninn import DIR --merge [--label TEXT] --pretty

Without `--merge`, run `bin/muninn-install` first. Import replaces a store that holds no owner data.

Before a merge, run `muninn export --to OWN_DIR` first. It is a copy of the own store. The merge makes no copy.
`--merge` adds the data of the bundle and keeps all local data. `--label TEXT` replaces the label of that origin.

- `store_exists` (exit 2): a plain import found owner data. Nothing changed.
- `bundle_invalid` (exit 2): the folder, the manifest, a file name, a SHA-256, the schema or the store is bad. Nothing changed. A schema 2 or schema 3 bundle adds `release` (`cfd04b4`). Install that release first.
- `bundle_is_local` (exit 2): the bundle is of the local store. Nothing changed.
- Exit code 3 means the writer lock is held. Wait and retry.
- The plain answer has `files`, `counts` and `aliases`.
- The merge answer has `origin`, `label`, `files`, `added`, `removed`, `scopes` and `counts`. A second merge of the same bundle adds nothing.
- The plain import replaces the settings of this computer. The merge changes no setting.
- A schema 4 bundle is accepted. The bundle files do not change.
- Afterwards run `muninn origins` and `muninn doctor`.

Privacy: a bundle holds full tool output with no redaction, also secrets. It also holds the tombstone hashes of erased items.
Merge only a bundle that you trust. Delete the bundle folder after the merge.
