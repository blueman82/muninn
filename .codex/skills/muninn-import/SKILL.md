---
name: muninn-import
description: Read a bundle from `muninn export` into a fresh muninn install with `muninn import`. Use when the user moves muninn memory to a new computer.
allow_implicit_invocation: false
---

# muninn import

    muninn import DIR --pretty

Run `bin/muninn-install` first. Import replaces a store that holds no owner data. It never merges.

- `store_exists` (exit 2): the data home already holds events, knowledge, tombstones or other owner data. Nothing changed.
- `bundle_invalid` (exit 2): the folder, the manifest, a file name, a SHA-256 or the store is bad. Nothing changed.
- Exit code 3 means the writer lock is held. Wait and retry.
- The answer has `files`, `counts` and `aliases`. With a new home folder, `aliases` is 1 or more.
- The bundle settings replace the settings of this computer.
- Afterwards run `muninn doctor`.
