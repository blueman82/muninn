---
name: muninn-erase
description: Forget stored content with `muninn erase`. Use only when the user explicitly asks to erase, forget or remove a session, event or text match from muninn memory (for example a leaked secret). Never run it on your own initiative.
allow_implicit_invocation: false
---

# muninn erase

Preview is the default:

```sh
muninn erase --session S | --event REF | --match TEXT
```

Apply the specified erasure:

```sh
muninn erase --session S | --event REF | --match TEXT --yes
```

`--session` and `--keep-session` accept a full id or a short id of 8 characters or more, as `muninn search` shows it. The lookup is that of `muninn session`.
The answer of `--session` has `session` with the full id. The answer of a keep erase in the live store has `keep_sessions` with the sorted full ids.
A short id of two or more sessions gives exit 2 with `ambiguous_session`, or with `keep_session_ambiguous` for `--keep-session`. The answer has `matches`, the sorted list of each full id that fits.

A short id of no session gives exit 2 with `unknown_session`, or with `keep_session_unknown` for `--keep-session`.
An id of fewer than 8 characters that is not a full id gives exit 2 with `session_id_too_short`.
After these errors no event goes, and Muninn writes no tombstone.

A full id (a lowercase UUID) with no stored session erases as before. It writes the session tombstones and gives exit 0.
If no tombstone has the id, the answer has `"note": "no_stored_session"`. A dry run also has this note.
A bundle uses the same short id rules.

Erase the data of one `origin` with `--origin`. It removes all data that a merge added from one bundle. `--origin` takes an `origin` id or a label:

```sh
muninn erase --origin ID_OR_LABEL
muninn erase --origin ID_OR_LABEL --yes
```

Without `--yes` it changes nothing. With `--yes` it removes the events, texts, raw lines, sources, knowledge, tombstones, scrub records and journal entries of that `origin`.
A subsequent merge of that `origin` adds the data again. `muninn origins` lists the `origin` values.

`--origin local` gives exit 2 with `origin_local`. An unknown `origin` gives exit 2 with `origin_unknown`. A label of two `origin` values gives `origin_ambiguous`.

`--event` and `--session` accept a ref or session that ends with `@ORIGIN`. `--origin` also limits `--match`, `--session`, `--event` and the keep selectors to that `origin`.
SessionStart shows imported knowledge with its label. A user who does not want it runs `muninn erase --origin LABEL --yes`.
Follow the same procedure: dry run, approval, then `--yes`.

Erase in an export bundle with `--bundle DIR`. The live store does not change:

```sh
muninn export --to DIR
muninn erase --bundle DIR --keep-scope PATH --dry-run
muninn erase --bundle DIR --keep-scope PATH --yes
```

The procedure to give a colleague one subject is: export, erase in the bundle, then give the bundle.
`--keep-scope SCOPE` and `--keep-session ID` can occur two or more times. These selectors and `--keep-match TEXT` keep full sessions and remove each other session.
Keep selectors need `--bundle` or `--origin`. They do not mix with `--session`, `--event` or `--match`.

The erase in a bundle writes no tombstone and removes the tombstones of removed sessions. It writes the new SHA-256 values into `manifest.json`.
It removes the paths and the remote URLs of each project with no kept event.
The dry run in a bundle only counts and changes no file.

The answer has `dry_run`, `mode`, `bundle`, `removed` (counts only), `kept_sessions` and `residue`.
Errors (exit 2, no changed file): `selector_missing`, `selector_conflict`, `keep_needs_bundle_or_origin`, `keep_scope_unknown`, `keep_session_unknown`, `keep_nothing` and `bundle_invalid`. The session id errors also change no bundle file.
Follow the same procedure: dry run, approval, then `--yes`.

Erasure is permanent.
It secure-deletes rows and full-text entries.
It writes tombstones with IDs and hashes only to prevent reimport from sources and fork copies.

`--match` looks in `event` text, governed knowledge, `reason` values, expiry conditions, claims, `evidence`, and unresolved content.
It also looks in the archived raw lines, also for the text in escaped JSON format. Erase removes a line that matches only there as a full line.
When archived raw lines hold erased text after the erase, `residue` also lists `raw_line:N` with their count.

Erasure follows prior revisions and `support`/read links.
It removes affected `guides` from current use and fences `review` `requests`.
It clears candidate payloads and each affected decision locator, with pending intents before `evidence` admission.
Accepted revision metadata and historical receipts stay, but cannot put an erased body back.

Current `evidence` keeps checked source-path and selector metadata.
Do not claim that all possible provenance strings are content-free.

## Procedure

1. Run the dry run and show the listed targets.

2. Get the user's approval for that unchanged target set.

3. If `--match` is broad, warn that it can select unintended targets.

4. After approval, run the same command with `--yes`.

5. Report `not_covered` and `out_of_scope`.

6. Also report `vocab`, `residue`, and `review.retained_archives` if the result has them.

7. Report that Muninn does not erase provider transcripts, Time Machine recovery copies, or free disk blocks.

8. If the provider transcript files must also go, give their paths.

9. Do not remove provider transcripts.

10. If `aside_files` is not empty, warn that those databases can contain erased text.

11. Show the `aside_remove` command for manual use.
    It is `rm --` with the listed literal paths.

12. Tell the user to remove aside databases.

13. Do not remove aside databases.

14. Run `muninn doctor --pretty` after erasure.

Erasure takes the writer lock.
If a poller pass runs at that time, it exits 3 (busy).
Dry runs can make an empty database when no database is on disk.
Live erasure of a missing database refuses with exit 4 and `store_unavailable`, without making one.

A completed command with `residue` exits 0.
These bounded checks do not prove that all forensic signs are gone.
They do not erase provider or remote copies.
Muninn writes tombstones before it removes content.
They replay first on the next start.
Keep the journal `tombstones.jsonl`.

Exits stay 3 for busy.
They stay 4 for hot journals and unavailable databases.
They stay 2 for bad arguments.

To change one text to `[scrubbed]` and keep the events, use `muninn scrub`.
