# 0034: Erase in an export bundle, keep selectors, imported knowledge at start

## Status

Accepted 2026-12-04. It changes ADR 0033 D7, D9 and D23.
- D22. The dry run counts with SELECT queries and changes no row. The erase with `--yes` drops the triggers `event_ad` and `source_line_ad`, deletes in set statements and creates the triggers again before the commit. The FTS rebuild after the commit stays.

## Context

A person can give a colleague the memory of one subject. The live store must stay complete.
Before this change, `muninn erase` worked only on the live store. It selected only by session, event or match.
A colleague could not remove the data of one imported person by name. Imported knowledge never showed at session start.

## Decision

- D1. A keep selector keeps a full session, with all its threads. It does not keep only the matching events.
- D2. A session is in a scope when at least one of its events has that scope.
- D3. Keep mode removes exactly the sessions that no keep selector names. It does not follow fork families.
- D4. Keep selectors need `--bundle` or `--origin`. On the live store with no `--origin`, they would remove almost all local data.
- D5. Keep selectors and remove selectors (`--session`, `--event`, `--match`) do not mix in one call.
- D6. A keep selector that names nothing is an error, and nothing changes. A typing error must not empty a bundle.
- D7. The new knowledge rule applies in a bundle. A knowledge entry stays when it has evidence in kept data.
- D8. On the live store, knowledge follows the rule of today. A revision with removed evidence loses its text.
- D9. In a bundle, a removed knowledge entry is deleted with all its rows. No marker row stays.
- D10. An evidence item is in a session when its provider and thread id name a thread of that session. The thread id includes its `@ORIGIN` end.
- D11. An erase in a bundle writes no tombstone, so the receiver gets no list of removed content. It also removes the tombstones and journal lines of removed sessions.
- D12. In keep mode, a tombstone stays only when it names a kept session or a thread of a kept session.
- D13. An erase in a bundle with a schema 4 store writes a schema 5 store.
- D14. `--origin TEXT` takes an origin id or a label. The id comes first. A label of two origins is an error.
- D15. Without `--origin`, `--session` and `--event` act on local data or on the `@ORIGIN` end, as today. `--match` acts on all origins, as today.
- D16. A keep erase on the live store with `--origin` writes session tombstones of that origin. A later merge of the same bundle then does not bring the removed sessions back.
- D17. Imported knowledge matches the current project when an event of its evidence has the scope of that project. The merge gives imported events the mapped local scope.
- D18. Imported knowledge goes after all lines of the local block, before the closing frame line. Thus the local block does not change.
- D19. `know context` lists imported knowledge in the new keys `imported_notes` and `imported_guides`. `--page` does not change.
- D20. The default label reads `git config --global --get user.name`. Then it reads the first comma field of the account full name. Then it takes the name of the home folder.
- D21. This ADR records the decisions of this change. It changes ADR 0033 D7, D9 and D23.
- D23. An erase in a bundle removes each `scope` row and `scope_path` row that no kept event uses. The `remotes` of `manifest.json` keep only the scopes that stay. A path or a remote URL names a project, so a removed project must not stay in the bundle (D11).

## Consequences

- The erase in a bundle writes no tombstone. A tombstone is a list of removed content, so the receiver would learn what the sender removed. The sender gives a smaller bundle and nothing else.
- ADR 0033 D7 changes. The default label is the git name, then the account name, then the home folder name. `--label TEXT` still overrides it.
- ADR 0033 D9 changes. SessionStart and `know context` show imported knowledge of a matching project. It has its own part after the local part. Each item names its person. The frame text says that these items are guidance of a different person, not of the local user. A colleague who does not want it runs `muninn erase --origin LABEL`.
- ADR 0033 D23 changes. A bundle after an erase holds no tombstones of removed sessions. A bundle with no erase still holds the tombstone hashes of the exporting store.
- The live store stays as it is during an erase in a bundle. The erase takes no writer lock and never opens the live store.
- A bundle that fails its SHA-256 check gives `bundle_invalid`, and no file changes.
- The erase writes the store, the journal and the manifest in this order. An error before the first replace leaves each bundle file as it was.
