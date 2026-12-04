---
name: muninn-export
description: Write the muninn store to a bundle folder with `muninn export`. Use when the user asks to move or copy muninn memory to another computer.
allow_implicit_invocation: false
---

# muninn export

    muninn export --to DIR [--label TEXT] --pretty

DIR must not exist or must be an empty folder. Otherwise the answer is `export_target_exists`.

- The bundle holds `manifest.json`, `muninn.sqlite`, `tombstones.jsonl` and the setting files that exist. It holds no logs.
- `--label TEXT` names the store in the manifest. The default is the name of the home folder. A person who merges the bundle sees this label.
- The answer has `to`, `files`, `counts` and `raw_backfill`.
- Export takes the writer lock. Exit code 3 means it is held. Wait and retry.
- Exit code 4 means there is no usable store.
- The bundle holds all stored text and full tool output with no redaction, also secrets. It also holds the tombstone hashes of erased items. Keep the folder private, and delete it after the move.
- Before an export to a different person, run `muninn scrub` and `muninn erase` first.
- Next steps: copy DIR to the new computer, run `bin/muninn-install` there, then `muninn import DIR`. A different person runs `muninn import DIR --merge`.
