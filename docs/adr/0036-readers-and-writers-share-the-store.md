# 0036: Readers and writers share the store

## Status

Accepted 2026-12-24. It changes ADR 0035: the rules `reads_waiting` and `search_slow`, and the smallest number of calls for a p95 rule.

## Context

The store is one SQLite file with the journal mode `delete`. In this mode a commit waits until all readers stop. A commit that waits also keeps new readers out.

No earlier ADR records the reason for this mode. The code has the check, but not the decision.

The measurements come from one store of 4.8 GB in December 2026.

- `doctor` ran `quick_check` on the live store. The read took 33 to 35 s, and no commit could finish in that time.
- A background commit waited up to 5 s for a reader. In that time each new search waited too.
- For an empty transaction too, the commit must have the exclusive lock. The learner made such commits each 5 s.
- `erase` during a read of more than 5 s stopped with a traceback. A recorded erase could stay open.
- A read of more than 5 s at the start of the poller stopped the poller with exit 1.

## Decision

### Journal mode

- D1. The journal mode stays `delete`.
- D2. WAL is not used, for these reasons:
  - A command with read access only can open a `delete` store. There is no `-wal` file and no `-shm` file.
  - `muninn rebuild`, the installer, the export and the clone work on one file.
  - WAL also has one writer at a time. In the tests, WAL alone refused 12 of 339 hooks. With D8 and the note of ADR 0037, `delete` refused 0 of 339.
- D3. Look at WAL again when reads fail with `SQLITE_BUSY` in more than one week of a month. Do the same when `busy_skips` is in more than 1% of the passes.
- D4. A change to WAL needs SQLite 3.51.3 or newer, and a new ADR.

### The full check of doctor

- D5. `quick_check` reads a private copy. The copy is an APFS clone without a name. `doctor` holds `writer.lock` for 1 to 3 ms to make it.
- D6. Erase, scrub, merge and the start of the poller stop the check first. They wait up to 5 s for the copy to close. Thus no copy keeps erased text.
- D7. If the check cannot finish, `quick_check` is null. The top-level `ok` is then null too, with a `note` in plain words, and the exit code is 0. A `false` error-level check always gives `false` and exit 1. Exit 0 means "no error found", not "all checks finished".

The installer reads only the exit code. Exit 1 for an unfinished check would stop an install that has no fault.

### Background writers

- D8. A background commit waits 1 s for a reader. Then it rolls back and tries again: the poller at its next pass, the learner after 5 s. After 5 busy passes in a row, a pass waits 3 s.
- D9. A learner transaction with no change ends with `ROLLBACK`. The commit of `reapply_tombstones` stays, because it is the check before an erase.

### Erase, scrub and compact during a read

- D10. `erase`, `scrub` and `compact` answer `busy` with exit 3 when a read keeps their commit out. The note says that the run changed nothing and recorded nothing. If Muninn cannot remove the record of the erase, the answer is exit 4. It says that the erase can be recorded.
- D11. The poller completes a recorded erase after its next pass. It compares the identity, size and time of `tombstones.jsonl` with the last completed ones. This look takes no lock.
- D12. A read at the start of the poller does not stop the poller.
- D13. `compact` needs free disk space of two times the pages in use.

### Alert rules

- D14. There is no rule `reads_waiting`. A read does not wait 4.9 s for a background commit after D8. `search_slow` and `reads_failing` stay.
- D15. The commands of the learner count for errors, but not for the time in `search_slow`.
- D16. A p95 rule needs 21 calls in its window. With 20 calls, the p95 is the largest value, so one slow call starts an alert.

## Rejected

- Remove `quick_check` from `doctor`. It is the only full check for damage that a user can run.
- Read the live store in parts, or stop the read for each writer. Only 3 of 117 checks finished.

## Consequences

- `doctor` is a user of `writer.lock`. `CLAUDE.md` names it in the list of these commands.
- `quick_check` is null without write access, without APFS, behind a lock of more than 15 s, or after a stop.
- The copy has a name for some milliseconds. A kill in that time leaves the copy. The next `doctor`, erase, scrub or start of the poller removes it.
- A long read makes new data late, as before. The data goes in after the read ends.
- A recorded erase can stay open until a read or a writer ends. A learning call can make this up to 10 minutes. `muninn search` can find the text for that time.
- Each usual erase causes one more replay at the next pass. It took 0.3 s on a store of 4.8 GB.
- ADR 0035 stays as it is. This ADR records the change.
