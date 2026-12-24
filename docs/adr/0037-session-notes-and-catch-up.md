# 0037: Session hooks write a note, and the poller captures

## Status

Accepted 2026-12-24. It changes how a session boundary becomes a learning request.

## Context

SessionEnd and PreCompact asked for a learning review directly in the store. A hook has 3 to 5 s. It took `writer.lock` without a wait.

- A read of the store or a poller pass made the hook answer `review_enqueue_busy`. The request was then missing.
- The last message of a session was frequently not in the index at that time. This occurred for 62 of 88 sessions.
- The catch-up was not a full replacement. It ignored a new session if the first line of its file had no time.
- The catch-up looked at the same sessions again and again. It logged nothing about a session that it ignored.

## Decision

### The note

- D1. SessionEnd and PreCompact write one small file in the folder `review-pending` of the data dir. For Claude and Codex, the hook opens no store and takes no lock.
- D2. The poller captures the session after its next good pass. It uses only notes from before that pass began. Thus the last message is in the index.
- D3. A note holds the provider, the event, two Cursor settings and native fields from a fixed list. The fields are ids, paths, counts and codes. A note holds no chat text.
- D4. The folder has mode 0700 and the files have mode 0600. The limits are 1,000 files and 8 KiB for each file. A note without room is a logged loss.
- D5. The Cursor hook writes the note and then does its import. Recall needs the import directly after a compaction. If the import fails, the poller repeats it.

### A note is untrusted input

- D6. Muninn reads only a regular file of at most 8 KiB. It follows no link and does not wait on a pipe.
- D7. If the folder is a link, the hook, the poller and erase do nothing in it. The poller removes only names that Muninn writes.
- D8. A fault of one note does not stop the next note, the learner or the poller. Muninn removes a note with damaged content immediately. After a different error, it logs a code and keeps the note for one day at most.
- D9. Erase removes the notes of the erased sessions after its commit. A fault of a note does not change the answer of the erase. A note that stays brings no erased text back, because the capture finds no session.

### Catch-up

- D10. A session is new if its earliest dated event in the index is at or after the start of learning. The time of the first line in the file does not count.
- D11. The catch-up takes only a session with no new lines for one hour. After a refusal it tries again after one hour, or with new lines.
- D12. Sessions stored before the first catch-up of this release stay with their hooks. A history mark for them would drop the first part of a session that runs during the upgrade.
- D13. The log gives the number of these sessions in `review_catchup_started`. It also has the events `review_catchup_history` and `review_catchup_refused`. They hold no content (ADR 0004).

## Rejected

- A longer wait in the hook. A read of 5 s or more is longer than the time that the provider gives.
- A capture in the hook, with a note only after a refusal. The last message is then not in the request.

## Consequences

- A request waits for the poller, usually less than a minute. During a learning call it can wait up to 10 minutes.
- With the poller off, the notes wait. A manual `muninn ingest` does not read them.
- `muninn learn request --session REF` asks for a stored session by hand. All its open lines must be in one project.
- If `status.json` goes missing, the catch-up starts again at the current time. The log gives the number of sessions that stay with their hooks. The catch-up does not get them back.
- A waiting note can hold a path until the next good pass. `scrub` names such a file in `residue`.
- An older release reports the folder as an unexpected file. ADR 0001 does not let a user go back to an older release.
