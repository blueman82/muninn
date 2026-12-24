---
name: muninn-stats
description: Show muninn counts and index health with `muninn stats`. Use when the user asks how big the memory is, how many sessions or events are indexed, when the poller last ran, what is being skipped, or which release is installed.
---

# muninn stats

    muninn stats [--usage] --pretty

## Output fields

- `events`, `events_by_provider` and `sources` (provider, root, thread class and status).
- `last_pass` has `files_changed`, `events_added`, `skipped_files`, `unreadable_files` and `last_error`.
  - It also has `failed`, `errors`, `index_age_s`, `poller` and `alive_age_s`.
  - `last_error` is the name of the error class. It becomes null after the next correct pass of the poller.
  - `alive_age_s` gives the seconds since a running pass wrote its alive stamp. It is null between passes.
  - `alive_age_s` grows when something stops the poller in a pass and nothing starts it again.
- `reread`: `pending` and `of`. `pending` counts the active sources that the poller must read again after an upgrade changed the classifier. `of` counts all active sources.
  - `pending` usually goes down to 0. A source that fails or that the poller skips stays in `pending`.
  - Then examine `last_pass.failed`, `unreadable_files` and `skipped_files`.
- `knowledge` counts the items of each durable value: `active`, `withheld`, `retracted` and `erased`. This value alone does not tell if an item is current.
- `evidence` counts the evidence of each value: `live`, `changed` and `erased`.
- `review` has schema 1, `requests_by_state`, `calls_by_state`, `oldest_pending_age_seconds`, `last_progress_age_seconds`, `unresolved_items` and `usage`.
  - The two ages are 0 or more, or null. `usage` is the sum of the usage that each call reported. An unknown part stays null.
- `review.admission.enabled` is `true` when learning is on. It does not prove provider access, a scan or a correct learning run.
- `review.eligible_records` and `completed_records` count the indexed prompt and reply lines. Each provider, thread and line counts one time.
  - A record is complete with a correct receipt (also `no-change`) and with current indexed provenance.
  - Current provenance must have an admitted end that matches. It must also have live evidence of the same request for each record.
  - Equal ends alone prove nothing about the records between them.
  - Missing, changed or erased inputs stay as unknown gaps. They lower the available numbers and keep the audit receipts.
  - The health count reads no transcript. Records that overlap or have many parts count one time.
  - A newer receipt can come together with an earlier gap. These counts are not cursors and not totals of erased content.
- The durable coverage stays after a log turns off or rolls. `observed_enqueue_busy` counts only the busy log lines that the logs keep, or is null.
  - `busy_count_complete` is always `false`. A count of 0 does not prove that no acknowledgment went missing.
  - Muninn does not keep the exact cause of each refusal of a source.
- `db_bytes` and `db_space.free_ratio`. With a high ratio, the poller makes the file smaller at a quiet time.
- `install_sha` is the pinned release. Compare it with `git rev-parse HEAD` to find an upgrade that did not run.
- `hash_mismatches`, `skipped_lines`, `issues` and `flags` (marker, replay, and older redacted and cut rows).
- `distinct_texts` counts stored event texts. Events with the same text share one.
- `raw_lines` counts archived raw transcript lines. Equal lines share one.
- `retrieval_outcomes` comes from the call logs. `window_lines` counts the log lines that Muninn could parse.
  - `search` has `calls`, `zero`, `outside` and `noterms`. `hook_prompt` has `calls`, `zero`, `outside` and `floor`.
  - These count the calls that found nothing, and the cause. They do not prove that a memory went missing.
- `ai_commands` counts the muninn commands of AI sessions in the call logs.
  - `sessions_total` counts the AI sessions with one or more commands. `sessions_with_lookups` counts those with one or more lookups.
  - `sessions` lists the 20 newest sessions with `actor`, `commands`, `lookups`, `by_command` and `last_at`.
  - `sessions_without_lookups` counts indexed `claude` or `codex` primary sessions with no lookup. Each changed at or after the oldest call record.
  - A lookup reads knowledge or session text. The lookups are `search`, `open`, `quote-check`, `sessions` and `session`.
  - The `know` commands `list`, `show`, `search`, `context` and `unresolved` are also lookups.
  - A command of a subagent counts for its session. Hook lines, commands in a plain terminal and learning runs do not count.
  - A log write that the system refuses lowers the other counts. An example is the Codex sandbox. It can make `sessions_without_lookups` larger.
- `start_ratings` gives the ratings that AI sessions give to their start memories. It reads the 50 sessions with the newest start blocks.
  - It has `sessions_limit` (50), `sessions_read`, `sessions_unresolved`, `by_provider`, `by_memory` and `unresolved_by_provider`.
  - Each entry counts `useful`, `noise`, `uncertain` and `unassessed` items. `unassessed` means that the session has no rating line for the item.
  - An unresolved session has no single indexed session. Its items are not in these four counts.
  - `unresolved_by_provider` counts the items of unresolved sessions for each provider. The part holds counts and memory IDs only.
- `--usage` adds the counts of muninn calls that the transcripts of each session show.

`skipped_files` counts files that are tombstoned, that Muninn cannot identify, or that are copies. An erased session counts until its provider files go away. The output holds counts only, and no transcript text.
