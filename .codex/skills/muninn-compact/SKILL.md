---
name: muninn-compact
description: Reclaim muninn database space with `muninn compact`. Use when `muninn doctor` warns db_free_space or `muninn stats` shows a high `db_space.free_ratio`, or when the user asks to shrink or vacuum the muninn database.
---

# muninn compact

    muninn compact --pretty

Runs VACUUM under the writer lock and reports `compact.bytes_before` / `bytes_after`.

- Requires free disk space of two times the size of the pages in use (database size without free pages). Do not bypass a refusal for insufficient space.
- Blocks the poller and other writers. Exit code 3 means that a writer holds the lock or a long read is active; wait and retry.
- The poller does this work when it is necessary, at a quiet time. Use the command only if the user does not want to wait.
- Check `muninn stats` first. Compact when free pages are high; doctor warns at 25% or 64 MB.
- Run `muninn doctor` afterwards.
