# Architecture decision records

Each record documents its status, context, decision, and effects.
Recorded dates identify `acceptance`.
Each `exception` or deferred decision has an explicit status.

| # | Decision |
|---|---|
| [0001](0001-one-pinned-release.md) | Only one pinned release. Upgrade at the current path. |
| [0002](0002-installer-modes.md) | The installer has two modes, `--fresh` and `--upgrade` |
| [0003](0003-interpreter-resolution.md) | `bin/muninn` finds its interpreter at run time |
| [0004](0004-content-free-logs.md) | Each log and report is allowlisted and holds no transcript text |
| [0005](0005-no-hash-chained-call-log.md) | Defer hash-chained `call` logging |
| [0006](0006-mechanical-standards.md) | Apply engineering standards with automated gates |
| [0007](0007-recall-off-by-default.md) | Per-prompt recall starts off on a new install. ADR 0027 replaces it. |
| [0008](0008-install-wrapper.md) | Select the install mode automatically and give a read-only preview |
| [0009](0009-uninstall.md) | Keep data by default during uninstall |
| [0010](0010-chatgpt-handoff-sessions.md) | Classify Codex ChatGPT-handoff sessions as primary |
| [0011](0011-one-way-schema-migration-with-snapshot.md) | Snapshot the store before a one-way schema upgrade |
| [0012](0012-keyed-content-tombstones.md) | Use keyed HMAC content tombstones with a durable secret. Superseded by ADR 0029 for the key. |
| [0013](0013-cursor-imports.md) | Import Cursor history during full `ingest` |
| [0015](0015-default-learning-policy.md) | Install the repository learning policy by default. Replaced by ADR 0026. |
| [0016](0016-confirm-legacy-macos-recovery.md) | Get approval before repairing a matching older macOS record without a disk ID. Replaced by ADR 0026. |
| [0017](0017-learning-scope-and-recovery.md) | Select learning scope and recover bounded `review` errors. Replaced by ADR 0026. |
| [0018](0018-conversational-memory-decisions.md) | Connect user decisions to unchanged memory candidates. Accepted 2026-10-29, changed by ADR 0026 (user-decision rules only). |
| [0019](0019-current-codex-interface.md) | Follow the current trusted Codex interface with one initial checked rule. Replaced by ADR 0026. |
| [0020](0020-owner-unknown-call-acknowledgement.md) | Accept one named historical uncertainty, and keep its condition, charge and generation fence. Replaced by ADR 0026. |
| [0022](0022-provenance-trust.md) | Trust user lines by provenance, not wording. The proof is the full cited user message, plus the assistant reply directly before an agreement. Accepted 2026-11-15, revised 2026-11-16. Changed 2026-11-25: agents see the clean sentence and get the full user message only with `muninn know show --proof`. |
| [0023](0023-no-read-limit-before-the-window.md) | Lines before the window start do not count against the source read limits. Accepted 2026-11-16, changed by ADR 0026. |
| [0024](0024-leave-unfinished-start.md) | Keep an unfinished first-policy upgrade start as it is, with one record mark. Replaced by ADR 0026. |
| [0025](0025-own-budget-for-each-window.md) | Each window gets its own read budget. Replaced by ADR 0026. |
| [0026](0026-simple-learning.md) | Simple learning: macOS only, `muninn learn on/off`, one settings file, one learner, one constant policy, one sentence for each error. Accepted 2026-11-24. No ADR has the number 0021. |
| [0027](0027-prompt-recall-advisory-or-off.md) | The prompt hook has two modes, advisory and off. It removes automatic recall and `recall-review`. Accepted 2026-12-02. It replaces ADR 0007. |
| [0028](0028-text-store-and-raw-line-archive.md) | Keep each event text one time and archive each raw transcript line, with plain hash keys and a migration from schema 2. Accepted 2026-12-03. |
| [0029](0029-plain-hash-keys.md) | Content tombstones and store keys are plain SHA-256 hashes. Muninn has no secret key. Accepted 2026-12-03. It supersedes ADR 0012 for the key. |
| [0030](0030-keep-everything-no-redaction-and-scrub.md) | Keep all text, no redaction, no cut. Add `tool_output`, `reasoning` and `muninn scrub`. Accepted 2026-12-03. It changes ADR 0028 and ADR 0029. |
| [0031](0031-portable-store-bundle.md) | Move the store with `muninn export` and `muninn import` through one bundle folder. Accepted 2026-12-04. |
| [0032](0032-only-schema-4.md) | Remove the schema 2 and schema 3 migration. The code knows only schema 4. Accepted 2026-12-04. It changes ADR 0011 and ADR 0028. |
| [0033](0033-merge-origins-schema-5.md) | Merge the store of a different person with `import --merge`. Schema 5 adds the `origin` of each record. Accepted 2026-12-04. It changes ADR 0031 and ADR 0032. |
| [0034](0034-erase-in-a-bundle.md) | Erase in an export bundle with keep selectors, and imported knowledge at session start. The default label is the git name. Accepted 2026-12-04. It changes ADR 0033 D7, D9 and D23. |
| [0035](0035-optional-local-monitoring.md) | Optional local monitoring with an exporter on 127.0.0.1, Prometheus, Grafana and alert codes in the hooks. Accepted 2026-12-06. It changes ADR 0001, ADR 0002 and ADR 0004. |
| [0036](0036-readers-and-writers-share-the-store.md) | Long reads and writes share the store. `doctor` does its full check on a private copy. Accepted 2026-12-24. It changes ADR 0035. |
| [0037](0037-session-notes-and-catch-up.md) | Session hooks write a note, and the poller captures the session after its next pass. Accepted 2026-12-24. |
| [0038](0038-erase-copies-and-leftovers.md) | One erase also changes the copies of the erased text, and `residue` names each leftover. Accepted 2026-12-24. It changes ADR 0028 and ADR 0030. |
