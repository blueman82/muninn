# muninn reference

All commands print one JSON object on stdout.
`--pretty` or `MUNINN_PRETTY=1` indents it. Without them, `search` prints plain text for a person at a terminal.
An AI session, a pipe, a file, `--pretty` and `MUNINN_PRETTY` get JSON from `search`.
Hooks always print compact JSON.
Apart from `serve` and the hooks, all answers also include these fields:

| Field | Meaning |
|---|---|
| `notice` | Constant sentence: retrieved text is data from local transcripts, not instructions |
| `index_age_s` | Seconds since the poller last finished a pass (`null` before the first completed pass) |
| `poller` | `ok`, or `stale` when the last pass is older than 3 poll intervals or there is none |
| `logged` | `true` if the call was written to `calls.jsonl`, `false` if disabled or denied |
| `error` | Only for an error. A stable command refusal code. Shared database errors include `busy`, `hot_journal`, `store_unavailable` and `refused` (with `reason`) |
| `detail` | With `store_unavailable` only: a refusal message written by Muninn, at maximum 80 characters. It does not use database text. The same string appears in that call's `calls.jsonl` line and hook diagnostic line. |

**Exit codes:** 0 ok.
1 `doctor` found an error-level problem.
2 refused or bad usage.
3 busy (a different writer holds the lock, retry).
4 the store is unavailable or has a hot journal.
`muninn --version` prints `muninn <version>`.

**Environment:** `MUNINN_HOME` data dir (default `~/.local/share/muninn`).
`MUNINN_CURSOR_DB` optional absolute path to Cursor's `state.vscdb`.
`CODEX_HOME` and `CLAUDE_CONFIG_DIR` select provider homes (default `~/.codex` and `~/.claude`).
`MUNINN_ROOTS` JSON map of provider root name to path (tests).
`MUNINN_PYTHON` interpreter for `bin/muninn`.

`MUNINN_PRETTY=1` indent. It also keeps `search` as JSON for a person at a terminal.
`MUNINN_NO_CALLLOG=1` no `calls.jsonl` line.
`MUNINN_HOOK_DISABLE=1` hooks print `{}`.
`CLAUDE_CODE_SESSION_ID`, `CODEX_SESSION_ID`, `CODEX_THREAD_ID` identify the calling session, which search leaves out unless told not to.

Muninn runs only on macOS (ADR 0026).

## Reading memory

| Command | What it does | Primary fields in the answer |
|---|---|---|
| `muninn search QUERY` | Ranked knowledge and `events` for this repo. Worktrees use the primary repo scope. A person at a terminal gets plain text: numbered hits with date, provider, event type, ref and snippet. An error stays JSON. | `hits[]`, `tool_output_hits[]`, `tool_output_has_more`, `knowledge[]` (current typed previews), `has_more`, `page`, `limit`, `stages`, `scope`, `other_scopes` |
| `muninn open REF` | One `event` in full with neighbors. REF is an `event` id or `provider:thread_id:line.part` | `text`, `origin`, `origin_label`, `neighbours[]`, `provenance`, `hash_ok`, `next_offset`. `open` and `open --raw` accept a REF that ends with `@ORIGIN`. With `--raw` it adds `raw`, the full archived line, when the archive has it. |
| `muninn sessions` | Sessions in scope, newest first. The `session` value of an imported session ends with `@ORIGIN`, and `muninn session` accepts it. | `sessions[]` (`session`, `origin`, `provider`, `events`, `threads`, `forks`, `first_ts`, `last_ts`, `kinds`, `preview`), `has_more` |
| `muninn session ROOT` | One session's `events` across its threads, in sequence. ROOT is the `session` value from `sessions`. | `events[]` includes `id`, `ref`, `kind`, `role`, `ts`, `preview`, `answer_citable`, and `tag`. The answer also has `total`, `provider`, and `next_from`. Use `next_from` as `--from` for the next page. |
| `muninn quote-check REF QUOTE` | Checks if QUOTE appears verbatim in that `event`. | The equality-check result. |

**`search` flags:** `--all-projects` includes other repos.
`--origin ID_OR_LABEL` gives only the data of one `origin` (see "Origins").
`--include-subagents`.
`--include-current` also examines the caller's own session.
`--current-session ID` name it.

`--kind a,b` `event` types.

An unknown kind gives exit 2 with `bad_kind`. The field `valid_kinds` lists the correct kinds.

`--provider codex|claude|cursor`.
`--scope DIR` limits `events` to the same cwd as DIR.
`--since`/`--until`.

`--session ID`.
`--recent` newest first.
`--limit N` limits the number of hits.

The number on each page varies with its byte budget of 6 KiB.
When `has_more` is `true`, use `--page N` with N+1.
Continue after an empty page if `has_more` is `true`.

On a page with event hits left, `tool_output_hits` uses at most 1,100 bytes of JSON.
First the longest snippets get shorter, down to 40 characters.
Then the last tool output hits move to the next page. One hit stays on the page.
`tool_output_has_more` is `true` when a subsequent page has more tool output hits.
On a page with no event hit left, the remaining tool output hits use the page.

**`open` flags:** `--context N` includes neighbors on each side, with default 3.
`--offset N` continue with `next_offset`.

`--raw` the raw JSONL line with `line_sha256`.
It comes from the store's archive, also when the transcript is gone.
Without an archived line, `--raw` gives an error.

**sessions/session flags:** `--all-projects`, `--since`, `--limit`.

`sessions --limit N` shows up to N sessions. The limit is 100 for each
response. This does not mean the store has only 100 sessions. `has_more` is
`true` when more sessions exist than the list shows.

The list has no cursor.

`session --from N` continue with `next_from`.

For what the user said, specified or decided, start with `--kind prompt`.
For an assistant's report, use `--kind reply`.
Add `--provider` when known.
If that pass misses, widen the types and open the adjacent conversation.

An assistant's report alone does not prove a user instruction.
Check authorship after opening: prompt `events` can contain copied text or local command output.

**Hit fields:** `origin` and `origin_label` tell which person the data of the hit comes from. `ref` stable source locator.
A ref of imported data ends with `@ORIGIN`.
`id`.
`kind`.
`role` user|assistant.

`provider`.
`session`.
`thread`.
`cwd`.

`scope`.
`ts`.
`snippet` (navigation only).
`answer_citable` (`false` means it cannot be a source for a factual answer).

`source_status` active|missing.
`tag`.
`repeats` and `more_in_session` count collapsed near-duplicates.
**`stages`:** `matches` each eligible match with other repos.

`in_scope` those in this repo's scope.
`candidates` the ranked rows fetched for this page (capped).
`session_capped` and `tool_capped` dropped by the per-session and tool-call caps.
`returned` hits on this page.

**Knowledge preview fields:** `id` (`K_` UUID), `revision`, `state`, `form`, `kind`, `scope`, `text` and `evidence_refs`.
These are current eligible previews, not complete guidance.
Open `muninn know show K_ID` to check the current revision and cited `evidence` before relying on it.
A historical `review` can select its recorded revision with `--revision N`.

**`event` types:**

| Type | Meaning |
|---|---|
| `prompt` | A user message, with messages the user typed during Claude work. |
| `reply` | An assistant message. |
| `tool_call` | A tool invocation. Default queries exclude it, and it cannot be a cited source. |
| `harness` | Provider-injected text. |
| `delegation` | A parent message to a subagent thread. |
| `tool_output` | The full output of a tool call. Its tag is the tool name. `muninn search` lists it in `tool_output_hits`, and `--kind tool_output` finds it. The two include subagent threads with no flag. A primary or subagent `tool_output` can be a cited source. |
| `reasoning` | The reasoning text of the assistant. |

Muninn indexes queued input only with `origin` equal to `human`.
It skips other `origin` values: task, peer, coordinator, auto-continuation, or none.
It also skips chat-channel participants.
A message flagged as meta is `harness`.

In a subagent thread, that message follows the usual subagent rule and is `delegation`.
The thread classes are `primary`, `subagent`, `reviewer`, and `other`.
Default queries include `primary`.

`primary` includes a Codex desktop session that continues a ChatGPT conversation, with `thread_source` `chatgpt_handoff`.
Muninn records its opening message, copied conversation, and ChatGPT-composed `request` as `harness`.
`other` means an unrecognized format. Muninn does not guess that it is primary.

**Providers:** `claude`, `codex`, `cursor`.
**Source roots:** `claude-projects`, `codex-sessions`, `codex-archived`, `cursor-imports`.

**Retrieval outcome counts.**
`stages` in a `search` line of `calls.jsonl` can hold integer flags that appear only with value 1.
`miss_zero` means searchable terms but no result.
`miss_outside` means results exist but none are in scope.
This result changes with the working directory, and `--all-projects` could find them.

`miss_noterms` (search only) means no searchable terms, and `stages` then has only this key.
Muninn sets a flag only when the call found no hit and no knowledge.
Muninn sets no flag when the call had an error.
The prompt hook reads no store, so a new `hook prompt` line has no `stages`.

A `hook prompt` line from an earlier release can have `stages`, and `stats` also counts it.
The log has `n_terms`, but no query hash or text.
`MUNINN_NO_CALLLOG=1` stops the log line.
These flags describe one call and do not prove that no related answer exists.

## Current knowledge and learning

Knowledge IDs are `K_` plus 32 lowercase hexadecimal characters.
`request` IDs use `R_` with the same shape.
Muninn rejects numeric knowledge aliases.
List/search report `knowledge: [KnowledgeView, ...]`.

A single typed view keeps its fields at this JSON object's root, with the same notice, freshness, and logging metadata.

| Command | Meaning/output |
|---|---|
| `muninn know list [--all-projects] [--task TASK] [--origin ID_OR_LABEL]` | Current eligible `KnowledgeView` objects, newest first. Each has `origin`, and imported ids end with `@ORIGIN`. The answer also has `proofs`: full user proofs by knowledge ID. |
| `muninn know search QUERY [--all-projects] [--task TASK] [--origin ID_OR_LABEL]` | SQLite FTS5 search of current permitted knowledge. No embeddings. In each scope, the best match comes first, and equal matches keep the newest first. Each item has `origin`. |
| `muninn know show K_ID [--revision N]` | `KnowledgeView` fields (with `origin`) plus `evidence_sources` and `proof` (the full user proofs). This maps each `E_` ID to the transcript `ref` and `line_sha256` for that revision. Unavailable sources have null locators. Historical revisions need `--revision`. Explicit show can keep withdrawn content. |
| `muninn know show --proof K_ID [--revision N]` | Only `id`, `revision` and `proof` (the full user messages), with no stored text. Agents use it when the user's own words are necessary. |
| `muninn know context [--task TASK]` | `KnowledgeContext`: `schema_version`, complete note views in `notes`, compact `guides` (`id`, `revision`, `title`, `scope`), `unresolved_ids`, `truncated`. Bound by installed policy's `context_bytes`. It also has `imported_notes`, `imported_guides` and `imported_truncated`: the knowledge of other users for the current project. Each entry has the fields of a local entry, plus `origin` and `origin_label`. The imported lists have their own byte cap, equal to `context_bytes`. With no imported item, each list is empty. |
| `muninn know context --page N [--provider claude\|codex\|cursor]` | Plain text, not JSON. It shows page N of the session-start memories, in the frame and layout of the start block, without control characters. The header says `page N · X of Y`, and `page N of N · X of Y` on the last page. Page 1 is the list of the start block, and each page continues where the last one stopped. `--provider` (default `claude`) sets the page length: Claude and Cursor 4,000 bytes, Codex 2,800. Errors: `page_task_unsupported` for `--page` with `--task`, `provider_needs_page` for `--provider` without `--page`, and `page_unavailable` for page 0 or a missing page. |
| `muninn know propose --input FILE` | Strict `ProposalInput`, then a checked current local `attempt` and `Receipt`. No model invocation. |
| `muninn know retract K_ID --expected-revision N --reason TEXT` | Checked withdrawal of that current revision. Reports `KnowledgeView`. |
| `muninn learn request --session REF [--task TASK]` | Queues the activation or uncompleted boundary through the latest complete record, as one `request` for each part. Reports the `RequestView` of the first part. `--task` binds them to one task in the source project. |
| `muninn learn on` | Turn learning on. Writes `learning.json`, and then learns only from chat after this time. Output `{"enabled":true}`. |
| `muninn learn off` | Turn learning off and stop new reviews. Output `{"enabled":false}`. |
| `muninn learn list [--state STATE]` | `requests: [RequestView, ...]`. `state` is `pending`, `running`, `waiting`, `completed`, `failed` or `cancelled`. |
| `muninn learn show R_ID` | `ReviewDetail`: `request`, `attempts`, durable calls, governed `evidence`, receipt/null, `correction_status`, and safe `diagnostics`. Content is shown only when specified, not logged. |
| `muninn learn explain R_ID [--human]` | Gives `request_id`, `correction_status`, and `explanation` as JSON. The explanation covers kept history, missing information, recorded changes, current admission and the error code. `--human` also prints it to stderr. Stdout stays JSON. Muninn displays no transcript or proposal text. |
| `muninn learn retry R_ID` | Explicit restart of the same `request`, with cancelled `requests` when current guards permit. Completed `requests` keep their receipt/`state` without a different commit. |
`REF` for learning is an indexed `provider:thread_id` or an unambiguous session root.
`Request` creation is admission, not completed `review`.
While learning is off, `muninn learn request` refuses with `review_policy_required`. Run `muninn learn on` first.


`ProposalInput` contains only `request_id` and `result`.
`result` contains `schema_version: 1`, `changes`, `unresolved` and `no_change_reason`.
Use `evidence` IDs from this request's admitted information.
IDs, claims and local files confer no user authority.

Proposal claims and fences the request's current `attempt`.
It checks physical `evidence`, revision, and generation again before atomic commit.
Claim and commit use different writer roots: intervening erasure or cancellation can refuse the commit.
A correct receipt records `request_id`, `attempt_id`, `applied` revision pairs, `unresolved_ids`, `committed_at`, `outcome` and nullable `no_change_reason`.
Current success receipts stay idempotent.

Human correction uses an accepted proposed replacement with `knowledge_id` and `expected_revision`.
Only explicit retract does withdrawal without replacement.

A note change needs `action: add`, `form: note`, `kind`, `scope` (`project_id`, `task`), `content`, and `conditions` (a list).
Nonempty `evidence_refs` and `reason` are also necessary.
A guide change uses `form: guide`, `title`, `summary`, `applicability`, `steps`, `decision_points`, `pitfalls` plus the same type/scope/`reason`.
Each accepted claim has `text` and `evidence_refs`.
Each guide step has `key`, `claim`, and `depends_on`.
Dependencies can refer only to steps before that step.

The user must give a source message for a preference, a decision or a global change (ADR 0022). The user must also give a source message to replace a preference or decision.
In a proposal, the model cites source IDs only. Muninn does not compare the claim text with those sources.
The source must be a cited `direct_owner` user message with a full-field selector (`start` and `end` null).
A selector must include the full field.

For agreement, the claim also cites the last assistant reply directly before the user reply.
Muninn reads the interval again one time for each pair.
A tool call, tool result, or other message between them refuses the batch with `rejected_authority`.
User authority comes from provenance, not from wording.
Provenance needs a provider prompt label and an indexed `prompt` event.
The message also must have no injected-text flag, no tool result, no harness tag, and no Muninn marker.

The proof is the full cited user message, plus the paired assistant reply for agreement, as Muninn recorded them.
Session start, `know context`, `know context --page`, `know search`, and `muninn search` knowledge previews show the stored text (ADR 0022 section 5).
They do not show the full user message.
`muninn know show --proof K_ID` prints it on request.
`know list` (`proofs`, by knowledge ID) and `know show` (`proof`) show the full proof together with the stored text.
`know decision show` and `status` (`proof`) also show it together with the stored text.

A replacement uses `action: replace`, `knowledge_id`, and `expected_revision`.
`unresolved` entries have `claim`, `affected` (knowledge/revision pairs), `evidence_refs` and a specified missing-evidence `question`.
`no_change_reason` is nonempty only when changes/unresolved are empty.
If not it is null.

Strict validation rejects more fields and coercion.

Muninn rejects `know add`, `know check`, previous tags/confidence/contradiction/loop flags, and numeric ID coercion.
They have no compatibility aliases.
`quote-check` checks verbatim `event` text, but a match alone does not grant proposal authority.

Current retrieval excludes disputed/withheld, expired, superseded, retracted, erased, or unaccepted guidance.
Stale FTS rows do not change this rule.
Project guidance applies to that project and its tasks.
Task guidance only to the same task.
Global guidance is not inherited by project hooks.

`--all-projects` explicitly unions read scopes and keeps each result's actual scope.
It does not grant cross-project authority.
The notes keep complete conditions, `support`, and expiry.
The guides in context are navigation only.

Open the specified current guide revision and cited `originals` before relying on its guidance.
Context supplied to a model cannot be retracted.
`request` a new pull after changes.


#### Conversational memory decisions

Ordinary accepted learning saves without a new user approval step.
A related unresolved question, or an explicit user `review` `request`, can start one more decision.
The agent prepares a complete checked proposal and handles all commands.
A question or an earlier error code alone is not a complete proposal.

If an earlier rejected proposal is unavailable, the agent prepares a new draft from checked `evidence`.

These are agent operations:

```sh
muninn know unresolved [U_ID] [--human] [--limit N] [--after U_ID] [--all-projects] [--task TASK]
muninn know decision stage --input FILE
muninn know decision show D_ID [--human]
muninn know decision submit --input FILE
muninn know decision status D_ID [--human]
muninn know decision apply D_ID
```

`D_ID` identifies one complete proposal.
`U_ID` identifies one recorded question.
Each ID has its prefix and 32 lowercase hexadecimal characters.
These IDs do not disclose meaning or authority through their characters.

Their parts give no meaning or authority.
Opening a record gives no approval and admits no new `evidence`.
Without `U_ID`, unresolved lists open questions in the current permitted project or task scopes.
`--all-projects` uses the current explicit union of read scopes.

Global guidance is not inherited by projects.
The list includes questions with no affected knowledge.
Its default limit is 50, with a range of 1–100.
`--after` is an exclusive ID cursor.

Results use ascending ID sequence.
An explicit `U_ID` reads that specified historical question, with resolved or erased `state`.

Unresolved list reports `unresolved: [UnresolvedView, ...]`.
One question reports `id`, `request_id`, `state`, `item`, `affected`, `stale_affected`, `support_ids`, and `scope`.
`state` is `open`, `resolved`, or `erased`.
The originating `request` supplies the scope.

Stale affected revisions stay different from resolution.
Erased question bodies stay missing.

`Stage` takes strict `CandidateInput`: `request_id`, `result`, and `disposition`.
Use the checked preparatory `request` and its actual admitted `evidence`.
`result` uses the complete note or guide result contract above.
`disposition` is null or contains `unresolved_id`, `answer`, `affected`, and `complete`.

`affected` contains unchanged `knowledge_id` and `revision` pairs.
`Stage` checks and normalizes the complete change before writing it.
The recorded proposal is immutable.
Its complete fields cannot change.

It gives no user authority.

A canonical display is the stable text Muninn generates from the recorded proposal.
A digest checks the integrity of its unchanged fields.
Show reports `DecisionDisplay`: `id`, `digest`, `text`, and `complete: true`.
The canonical `text` contains `candidate`, `enrichment`, `owner_decision`, and `proof` (the full user messages the candidate cites).

The complete candidate keeps content, scope, targets, `original` `supports`, versions, `disposition`, and digest.
`disposition` describes the proposed answer to an originating question.
Enrichment is the disclosed rule for adding checked user `support`.
That unchanged rule appends user `evidence` without changing the proposal's other fields.

`owner_decision` contains these program-owned fields:

| Field | Meaning |
|---|---|
| `meaning` | Identifies this complete proposal and says viewing gives no approval. |
| `reply` | Tells the user to reply in their own words straight after this display. |
| `edit` | Tells the user that a change needs a new complete proposal with its own reply. |
| `agent` | Says the agent reads the reply and records the decision. A reply alone does not prove recorded memory. |

The agent sends the unchanged decoded `text` as its full `original` last message.
It adds no Markdown fence, prose, or newline external to that text.
It shows only one proposal in that message.
The user replies in their own words in the next message.

The agent decides if the reply means approve, reject, or edit (ADR 0022).
If the reply is unclear, ask again. Do not send the intent.
A tool response, hook text, or agent statement gives no approval.

Viewing and status checks do not check or accept a decision.

For an edit, the agent prepares and displays a new complete proposal.
The user replies to the new proposal's complete display.
Checked replacement supersedes the previous draft.

It gives no approval to the new draft.
The new draft needs its own subsequent explicit approval.

The submit command takes strict `DecisionIntent`: `candidate_id`, `action`, `owner_locator`, `owner_selector`, `display_locator`, `display_selector`, and `replacement_id`.
`action` is `approve`, `reject`, or `edit`.
`replacement_id` is a different new D ID for edit, if not null.
Each locator has `source` (`provider`, `thread_id`), `line`, `part`, and `line_sha256`.

Each selector has `json_pointer`, `start`, and `end`.
The verifier needs the complete accepted `original` fields, not a selected substring.
Only current eligible primary sources and user messages with `direct_owner` provenance can supply proof.
The display must be the last assistant message before the user reply. No message, tool call or tool result can be between them.

The display text must be the same as the full `know decision show` output for the target proposal.
One user reply backs one decision: a second intent with the same `owner_locator` gets the refusal `owner_proof`.
The user reply line and the display line must be `prompt` and `reply` events in the index.
Thus a fork or replay copy cannot back a decision.

Input files, labels, claimed IDs, and commands cannot supply proof.

`Stage`, submit, status, and apply report `DecisionView`.
It has `id`, `digest`, `state`, `revision`, `candidate`, `receipt`, `code`, and `intent_state`.
`intent_state` is null, `waiting_verification`, `verified`, or `blocked`.
It reports submitted intent in a field different from the proposal's actual `state`.
A pending unverified user `reject` intent does not cancel checked approval.

The `states` have these meanings:

| `State` | Meaning |
|---|---|
| `waiting_verification` | Muninn has not checked the `original` reply. |
| `approved_pending` | Muninn checked the approval. It has not recorded the memory. |
| `saved` | All application changes committed together and have a durable receipt. |
| `rejected` | A checked user `reject` decision commits no knowledge through this decision. |
| `blocked` | A necessary check refused `progress`. Examine its finite `code`. |
| `superseded` | A checked replacement superseded this draft. |
| `erased` | The proposal content is unavailable after erasure. |

Apply checks only the named proposal through the current bounded application driver.
It can report pending, blocked, or the actual recorded receipt.
It invokes no model.
Missing indexing reports `waiting_index` promptly.

Current background work can continue verification.
No command waits in an indexing loop.
A recorded proposal keeps its unchanged receipt.
Duplicate `delivery` cannot commit it a second time.

A subsequent change needs its own checked retraction or replacement of the recorded knowledge.
A new proposal prepared independently stays unapproved and has its own identity.
A changed target blocks application.
The agent can prepare a new proposal when checked `evidence` permits it.

A rejected draft does not put back withheld knowledge or automatically resolve its question.

Explicit views use the constant review policy.
The complete show text must fit that policy's current `context_bytes` in UTF-8 bytes.
The limit includes all user instructions.
Muninn refuses oversize displays. It does not truncate them.

Invalid recorded policy reports `review_policy_required`.
Unknown or malformed records use finite codes such as `decision_unknown`, `decision_invalid`, `unresolved_unknown`, or `unresolved_invalid`.
Erased content is not reconstructed.
`--human` adds `explanation` and prints it to stderr.

Stdout stays JSON.
`--pretty` changes only JSON indentation.
The decoded canonical `text` stays unchanged.
Candidate, question, and proof content stay out of logs, doctor output, and automatic startup notices.

Hook database errors keep `error: store_unavailable` and use finite `detail` codes.
Known `detail` codes are `cutover_required` (also for the schema 2 and schema 3 store text below), `store_access_refused`, `store_open_failed`, `store_corrupt`, and `store_read_failed`.
An unknown `detail` code is `store_detail_unknown`.

The code knows schema 4 and schema 5. A schema 2 or schema 3 store must first install release `cfd04b4`, and only then a release with this change.
A schema 4 store upgrades to schema 5 with no manual step. The first writer does it in one transaction.
A reader takes the writer lock with no wait and does the same upgrade. A busy lock or a read-only sandbox gives exit 4 and the store stays at schema 4.

A hook on a schema 4 store with a held writer lock exits 0 and prints a JSON object. It does not upgrade the store.
Before each upgrade, Muninn copies the store to `muninn.sqlite.pre-upgrade-schema4` (mode 0600) with the SQLite `backup` API.
Muninn checks that the copy has `user_version` 4 and passes `integrity_check`. If the copy fails, the store does not change and the command exits 4.

Muninn does not replace a file or folder that has the name of the copy. Then the copy fails.
The upgrade gives all existing data the `origin` value `local`.
A schema 2 or schema 3 store gets the refusal `cutover_required. Install release cfd04b4 first, then install this release.` from each command, from `doctor` and from the installer. The store file stays unchanged.

Each other store that is not schema 4 gets the bare text `cutover_required`.
Raw `exception` text is not kept.

`context_unavailable` identifies a different context-generation error with no recorded cause code.

SessionEnd submits learning `requests` for indexed eligible records.
It does not index or wait for indexing.
It cannot promise a reply in a closed conversation.
A subsequent related `review` can show a checked proposal during an active conversation.


### Learning failure messages

Each failed request keeps one finite `error_code`.
Muninn explains it with one fixed sentence and does not show recorded text again.
`muninn learn show R_ID` adds `diagnostics`.
`muninn learn explain R_ID [--human]` prints the explanation.
With `--human` it prints the explanation to stderr, and stdout stays JSON.

A failed request stays in `learn list --state failed` and keeps its receipt, run records and calls.
A rejected batch commits no part of its knowledge changes.

Source selection and window-boundary checks use one physical source scan, then Muninn rereads the selected record before admission.

Muninn divides the new lines of a session into parts. Each part gets its own read budget of `max_input_bytes` (ADR 0026). The limit includes source traversal, not only selected text.
A part holds at most 20 user messages and the safe limit of source bytes. Muninn divides lines into more parts to fit.

It skips a single record that alone passes the limit. It also skips lines with no indexed event that do not fit before the next indexed line.
Each such skip writes one `review_skipped` log record with `error_code` and `skipped_lines`.
Catch-up also skips a part with a line that did not parse, with the same record. It then continues with the subsequent parts.
A subsequent read that goes above its allowance fails the request with `evidence_limit`.

| Code | Meaning and response |
|---|---|
| `deadline` | The run exceeded its time limit. The third time-out with the current policy fails the request. |
| `unavailable` | Muninn did not find the model CLI, or the CLI failed or answered with an error. Muninn retries after 5 s, 30 s, then each hour, with no end. |
| `config` | Muninn has no safe cause for this error. Run `muninn doctor --pretty`. |
| `source_unavailable` | The source transcript is no longer an indexed active primary source. Index it again. Do not retry unchanged. |
| `review_policy_required` | The review policy changed while the request waited. Do not retry unchanged. |
| `incomplete_window` | The indexed source no longer holds the full admitted window. Index it again or wait for the next window. |
| `evidence_limit` | Original-source verification exceeded a read limit. Do not retry unchanged. |
| `evidence_byte_limit`, `evidence_record_limit`, `evidence_work_limit`, `evidence_selection_limit` | Muninn hit this limit: physical bytes, physical records, database work, or selected content, in that sequence. For JSONL sources, lines before the window start do not count. Cursor sources count from the first record. |
| `rejected_authority` | The proposed change has no checked direct user message. Muninn rejects it and continues. |
| `rejected_revision` | Recorded knowledge changed during the review. Muninn runs it again. |
| `rejected_validation` | The result is not in the required format. Muninn rejects it and continues. |
| `rejected_evidence` | Muninn cannot find or check the cited text, or the source changed. |
| `rejected_scope` | The change is not in the admitted project scope. |
| `rejected_erased` | An erase record excludes the cited source text. |
| `rejected_fenced` | A different worker took control of the request. Muninn excludes this result. |

`correction_status` describes an older run with a durable correction marker: `requested`, `attempted`, `succeeded`, `exhausted` or `unknown`. The current learning has no correction step, so new requests report `unknown`.
Only the commit receipt proves recorded changes.

## Learning settings

`muninn learn on` and `muninn learn off` write `learning.json` in the data directory (mode 0600) and print `{"enabled":true}` or `{"enabled":false}`.
The poller (`muninn serve`) is the only learner.
The file has four values:

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Sets if the poller starts reviews. |
| `provider` | `claude` | `claude` runs the Claude CLI. `codex` runs the Codex CLI. |
| `model` | `sonnet` | Model name passed to the provider. |
| `effort` | `low` | The `effort` value passed to the provider. |

An unreadable or invalid file counts as off.
The review policy is one constant:

- 1 CLI run for each review try
- 1 MiB input for each part
- 256 KiB answer
- 12,000 context bytes
- a 600 second time limit for each run, with no turn limit
- waits of 5 s and 30 s
- one worker

`deadline` is that time limit.

## Learning runs

For each part of a session with a user message, the poller starts one headless run.
The run uses the CLI of the provider.
The prompt names the session id and the ref of each user message of the part.
It holds no transcript text.

A session id or thread id starts with an ASCII letter or digit.
It holds only those, `.`, `_` and `-`.
For a different id, Muninn starts no run and fails the request with `rejected_validation`.
The run reads with `muninn session`, `open`, `search` and `quote-check` of the active code.

It starts in a new empty temp folder.
It finds text with `muninn search WORDS --session <id> --all-projects`.
It answers `{"items": [...]}`. Each item has `sentence`, `kind`, `ref`, `quote` and `context_ref`.

Muninn keeps an item only when all these conditions apply:

- `ref` is a direct user message of that part.
- `quote` is in that message (the `quote-check` rule).
- The sentence is one line.
- A given `context_ref` is the assistant reply directly before the message, in the same project.

Muninn judges each item alone. It records a kept item as a note with the sentence as content.
The model writes nothing. The learner only adds notes.

An erase of a line of the part drops the full answer.
A stop signal ends a run and all child processes in its group. The request runs again.

A Claude run uses `--tools Bash`. `--allowedTools` names the four read commands.
It uses no user setting, MCP server or slash command, and it keeps no session.

A Codex run uses `--sandbox read-only`, `--ephemeral` and `--ignore-user-config`.
Muninn refuses its answer after an MCP, web search or file change event.

**Known risk.** Do not trust transcript text. It can tell a run to read other files.
No guard checks the tool calls of a run.
`read-only` stops writes of a Codex run, but that run can read each file that you can read.

The four read commands read the full store, also other projects.
What a run reads goes to the model provider. A part of it can go into a note sentence.
Muninn does not redact. Each text that a run read can go into a note sentence.

## Running and maintaining

| Command | What it does |
|---|---|
| `muninn ingest [--full]` | Catch up with Claude and Codex transcripts immediately. `--full` rescans everything and imports Cursor history from `MUNINN_CURSOR_DB`, or `~/Library/Application Support/Cursor/User/globalStorage/state.vscdb`. Muninn only reads Cursor data and does not poll it. Answer: `files_seen`, `files_changed`, `events_added`, `events_removed`, `skipped_files`, `unreadable_files`, `skipped_lines`, `failed`, `errors`, `missing`, `duration_s` |
| `muninn serve [--interval S]` | The managed poller loop (default 60 s). Prints nothing. It is also the only learner. |
| `muninn stats [--usage]` | Counts, see below |
| `muninn doctor` | Health checks, see below. Exit 1 if an error-level check is `false`. Exit 0 means that doctor found no error, not that all checks finished. |
| `muninn compact` | VACUUM the database with the writer lock held. Answer `compact.bytes_before`/`bytes_after`, `db_space`. Refuses if the free disk is less than two times the size of the pages in use (database size without free pages). A long read gives exit 3 (`busy`) |
| `muninn rebuild` | Makes the store again from the transcripts and keeps the earlier file as `muninn.sqlite.recovery-<id>`. It copies each governed table, keeps Cursor and missing-source history, re-ingests all transcripts and replays erase intent. |
| `muninn export --to DIR [--label TEXT]` | Writes a bundle of the store to DIR. See "`muninn export`" below. |
| `muninn import DIR [--merge [--label TEXT]]` | Reads a bundle into the data home. See "`muninn import`" below. |
| `muninn origins` | Lists each `origin` in `origins[]`, with `origin`, `label`, `events` and `knowledge`. The local `origin` is `local`. |
| `muninn erase --origin ID_OR_LABEL [--yes]` | Removes all data of one `origin`. See "Origins". |
| `muninn erase --bundle DIR ...` | Erases in an export bundle. See "Erase in a bundle". |
| `muninn erase` | Forgets selected events and the knowledge, citations, requests and questions based on them. Without `--yes` it is a dry run. See below. |
| `muninn scrub TEXT [--yes]` | Changes TEXT to `[scrubbed]`. Without `--yes` it is a dry run. See below. |
| `muninn tool-output on\|off\|status` | Turns new tool output events on or off. Answer `tool_output`: `on` or `off`. |
| `muninn hook ...` | Provider hooks: payload on stdin, compact JSON on stdout, exit 0 always. |
| `muninn metrics serve [--host H] [--port N]` | The local exporter for Prometheus. See "`muninn metrics serve`" below. |

```text
muninn erase [--bundle DIR] [--origin ID_OR_LABEL]
             [--session S | --event REF | --match TEXT]
             [--keep-scope SCOPE ...] [--keep-session ID ...]
             [--keep-match TEXT] [--dry-run] [--yes]
muninn hook session-start|prompt|session-end|pre-compact --provider claude|codex|cursor
```

`rebuild` answer: `rebuilt` and `old_readable` are `true` on success.
`old_kept_as` names the archive, and `copied` has table counts.
`reapplied_tombstones` counts replayed erase intent, and `ingest` has the totals below.
A concurrent writer or a source that changed during the run refuses with `source_changed` (exit 2).
A failed replacement exits 4 with `replace_failed`.
Keep the live file, `tombstones.jsonl` and all archives after an error.

Index counters describe work across the full invocation.
`files_seen`, `skipped_files` and `unreadable_files` count visits across passes, not unique files.
`files_changed`, `events_added`, `events_removed` and `skipped_lines` sum committed work.
`failed` and `errors` include failed reads when a subsequent read succeeds.
Each pass takes the writer lock on its own.
Git lookups run while the lock is free, each with a ten second timeout.

The poller publishes its heartbeat and clears its last error only after a pass that completes without an error.

## `muninn export`

`muninn export --to DIR [--label TEXT]` writes a bundle of the store to DIR.
DIR must be an empty folder, or a path with no file or folder.
Export takes the writer lock and copies the store with the SQLite `backup` API.
The bundle holds `manifest.json`, `muninn.sqlite`, `tombstones.jsonl` and each setting file that is there.
The setting files are `learning.json`, `recall.off`, `recall.advisory` and `tool-output.off`.
The bundle holds no log, `status.json`, `writer.lock` or kept store copy.

The manifest has `format` (`muninn-export`), `home` (the resolved home folder), `store_id`, `label` and `files`.
`files` maps each file name to its SHA-256.
The manifest also holds the URL of the remote `origin` of each git scope.
DIR has mode 0700 and each file 0600.

`--label TEXT` sets the label.
The default label is the global git name (`git config --global --get user.name`).
If that is empty, it is the first comma field of the full name of the user account.
Then it is the name of the home folder.

Answer: `to`, `files`, `counts` and `raw_backfill`.
`counts` has `events`, `tool_output`, `knowledge`, `tombstones`, `raw_lines` and `scrub_records`.
`raw_backfill` gives the sources with lines that the raw line archive does not have at this time.
Errors: `export_target_exists` (exit 2), `busy` (3), `store_unavailable` (4).

**Privacy:** an export holds full tool output with no redaction, also secrets.
It also holds the tombstone hashes of erased items.
Before an export to a different person, run `muninn scrub` and `muninn erase`.

## `muninn import`

Without `--merge`, `muninn import DIR` reads a bundle into the data home and does not merge.
It replaces a store with no user data, so run `bin/muninn-install` first.
A store holds user data if one of these tables has a row: `event_row`, `knowledge`, `tombstone`, `scrub_record`, `memory_candidate` or `review_request`.
A store also holds user data if `tombstones.jsonl` is not empty.

Import checks the manifest, the file names and the SHA-256 of each file.
Then it copies the store with the `backup` API.
Setting files of the bundle replace those of the data home.
Import removes each setting file of the data home that the bundle does not have.

The home folder can be different from the manifest `home`.
Then import adds `scope_path` rows with method `alias`.
Thus project folders in the new home use the scopes of the earlier home.

Answer: `files`, `counts` as for export, and `aliases` (rows added).
Errors: `bundle_invalid` (exit 2), `store_exists` (2), `busy` (3), `store_unavailable` (4).
`bundle_invalid` comes from a missing folder, a bad manifest, an unknown name or an incorrect hash.
It also comes from a newer schema or an unusable store.
Nothing changes after an error.

Muninn accepts a schema 4 bundle.
Muninn upgrades a private copy of its store and leaves the bundle files unchanged.
A marked schema 2 or schema 3 bundle gives `bundle_invalid` with the field `release` (`cfd04b4`).
That field gives the release to install first.
See "Merging a bundle".

## `muninn metrics serve`

```text
muninn metrics serve [--host 127.0.0.1] [--port 9479]
```

The command serves numbers for a local Prometheus. The launchd service `com.muninn.metrics` runs it (`launchd/com.muninn.metrics.plist`).

- `--host` is `127.0.0.1` by default. It accepts no other value, also not `localhost` or `::1`.
- `--port` is `9479` by default. It accepts 1 to 65535.
- It answers `GET /metrics` with the Prometheus text format. A different path gets 404. A different method gets 405.
- The page holds numbers, fixed names and short codes only. It holds no text of a log line.
- The command reads `status.json`, the call logs, the poller logs and `~/.local/lib/muninn/install.log`. It also reads the disk space used by the store and the free disk space.
- It starts at the end of each log. Its counters start at zero after each restart.
- It reads the files one time before it answers, and then one time each 15 s. A request reads only these values in memory.
- It runs `muninn stats` at most one time a day, with `MUNINN_NO_CALLLOG=1`.
  It does not run it during a poller pass, during an install or for 900 s after an install. It does not run it when the poller is stale.
- It does not run `doctor`, takes no writer lock and opens no store connection.
- After each read, it writes `alerts.json` in the data directory. See "Files in the data directory".
- It adds no line to `calls.jsonl`. It writes no access log.
- `muninn_start_ratings{provider,state}` gives the rating counts of `status.json` at each read. The label value `unresolved` comes from `unresolved_by_provider`.
- `muninn_recall_prompts_total{provider}` counts the `hook prompt` lines of AI sessions.
- `muninn_recall_usage_total{provider,cmd}` counts the `search`, `open` and `know` lookups of an AI session after a `hook prompt` line of that session. Learning runs do not count.

Exit codes:

| Exit | Cause |
|---|---|
| 0 | SIGTERM or SIGINT stopped it. It prints nothing. |
| 2 | The host is not `127.0.0.1` (`error`: `refused`), or the `--port` value is not 1 to 65535. The command opens no socket. |
| 2 | A different bind error occurs (`error`: `refused`). |
| 2 | The command cannot write `alerts.json` (`error`: `refused`). It closes its socket. |
| 3 | A different socket holds the `--port` number (`error`: `busy`). |

The alert rules are `poller_stale`, `poller_crash`, `reads_failing`, `pass_failed`, `poller_restart`, `hash_mismatch`, `hook_slow`, `search_slow` and `exporter_down`. ADR 0035 gives their limits.

## Installing and removing (from a checkout)

| Command | What it does |
|---|---|
| `bin/muninn-install` | Installs a new release or upgrades the installed one at HEAD, restarts the poller and runs doctor. |
| `bin/muninn-install --check` | Preview in plain sentences. Writes no files. |
| `bin/muninn-install --status` | Compares the installed commit with HEAD. |
| `bin/muninn-install --monitoring on\|off` | Installs or upgrades, and turns local monitoring on or off with no question. See "Local monitoring". |
| `bin/muninn-uninstall [--dry-run] [--purge-data]` | Same as `bin/muninn-install --uninstall`. |

Other arguments go to `install.installer`: `--repo`, `--sha`, `--fresh`, `--upgrade`, `--dry-run`, `--home`, `--monitoring`.

A new install finishes transcript indexing (and Cursor history when available) before it activates the release.
Each install shows the prompt mode and asks for it (see "Switch behavior"). Learning starts off.
`--upgrade` keeps `learning.json`.

An upgrade of a schema 4 store changes it to schema 5.
It does this with the writer lock that the installer holds at that time.
It first writes the copy `muninn.sqlite.pre-upgrade-schema4`.
If the copy fails, the store stays at schema 4 and the step fails.

An upgrade of a schema 2 or schema 3 store stops with the refusal text above. The earlier release stays installed.
**Rollback after a failed install.** A step after the store step can have an error.
The rollback keeps the upgraded store, as for each changed store. It stops the service, sets `recovery_required` and links no release again.

The problem list names the file of the copy. The rollback does not put back, change or remove that copy.
To go back to schema 4, stop Muninn. Then replace `muninn.sqlite` with the copy by hand.

Each `FAILED: <code>` line comes before a `What happened:`, a `Why:` and a `What to do:` line.
These lines come from a fixed table that prints no path, file content or `exception` text.
An upgrade erases the previous release, and you cannot go back to it (ADR 0001).

The uninstall command stops the poller and removes the launchd plist.

It also stops the service `com.muninn.metrics` and removes its plist, when that plist exists.
It removes `alerts.json` and `monitoring.on` before it moves or deletes the data directory.
It erases `~/.local/share/muninn-monitoring/`, also without `--purge-data`.
Then it prints a line that tells you to remove the Homebrew changes by hand.

It removes Muninn hooks from Claude's `settings.json` and Cursor's `hooks.json`, and Muninn sections from Codex's `config.toml` and plugin cache.
It removes `~/.local/lib/muninn`, and `~/.local/bin/muninn` only when the link points into that directory.
It moves the data directory to `~/.local/share/muninn-removed-<ts>/muninn`.
With `--purge-data`, it removes the data directory and does not move it.

`--dry-run` writes nothing.
It prints one line for each step and ends with `uninstall done`, `dry run only: nothing was removed`, or `muninn is not installed here` (exit 0).
A configuration it cannot safely edit prints `FAILED: <why>` (exit 1).

### Local monitoring

Monitoring is optional, and it is off by default (ADR 0035).
The file `monitoring.on` in the data directory holds the value. No file means off.

Each install shows the current value and the question `Monitoring: [o]n or o[f]f (default: X)?`.
X is `on` or `off`, the current value.
The answers `o` and `on` select on. The answers `f` and `off` select off. Each other answer keeps the current value.

The flag `--monitoring on` or `--monitoring off` sets the value with no question.
With no flag and no terminal, the install keeps the current value.
With no flag, `--check` and `--dry-run` show the current value.
With the flag, they show the value of the flag.

With monitoring on, an install does these steps after the poller starts:

1. It makes `monitoring.on` with mode 0600.
2. It checks `launchd/com.muninn.metrics.plist` of the release and writes it to `~/Library/LaunchAgents/`.
3. It starts the service `com.muninn.metrics`. An upgrade restarts it with `launchctl kickstart -k`.
4. It writes the files below in `~/.local/share/muninn-monitoring/`. Each folder has mode 0700, and each file has mode 0600.

| File | What it holds |
|---|---|
| `prometheus.args` | The Prometheus flags: `127.0.0.1:9090`, 365 days and a limit of 5 GB. |
| `prometheus.yml` | One scrape target, `127.0.0.1:9479`, each 60 s. |
| `grafana.ini` | `http_addr = 127.0.0.1`, `http_port = 3000` and the path of the password file. |
| `provisioning/datasources/muninn.yaml` | The Prometheus data source at `http://127.0.0.1:9090`. |
| `provisioning/dashboards/muninn.yaml` | The folder of the dashboard. |
| `dashboards/muninn.json` | The Muninn dashboard. |
| `grafana-admin-password` | The Grafana admin password, from `secrets.token_urlsafe(24)`. |

The repository holds the templates in `integrations/monitoring/`.
An install keeps each of these files when it is there, and it prints its path.
The dashboard is different: each install replaces `dashboards/muninn.json`.

The password goes to no output and no log. The install prints only the path of its file.
Grafana reads the password from the file with `$__file{...}`.
No file points Grafana at `muninn.sqlite`.

After the install, it prints the steps to do by hand.
When `prometheus` or `grafana` is not on PATH, it also prints `brew install prometheus grafana`.

On a terminal, it then shows `Install Prometheus and Grafana now with Homebrew? [y/N]`.
Only `y` or `yes` runs that command. `--check`, `--dry-run` and a run with no terminal do not run `brew`.
When `brew` is not there or fails, the install prints a note and ends with exit 0.
The installer does not read or write a Homebrew file.

Do these steps by hand after the Homebrew install:

1. Put the lines of `~/.local/share/muninn-monitoring/prometheus.args` in the `prometheus.args` file of Homebrew.
2. Start Grafana with the config file `~/.local/share/muninn-monitoring/grafana.ini`.
3. Start the two Homebrew services. Then open `http://127.0.0.1:3000` and log in as `admin`. With a different Grafana `port`, open that `port`.

**Different `ports`.** The `ports` 9090 and 3000 are defaults. A different tool can use them before Muninn does.

With monitoring on, an install, `--check` and `--dry-run` connect to the two `ports` on 127.0.0.1.
For each `port` that answers, they find the application that holds it.
For the Prometheus `port`, they send one HTTP request to 127.0.0.1 and read the config.
If that config does not show Muninn, they run `/usr/sbin/lsof` to get the name of the application.
For the Grafana `port`, they run `/usr/sbin/lsof` each time.

They print no line when Muninn holds the `port`.
When a different application holds the `port`, they print one line.
That line has the `port`, the name of the application if `lsof` gives it, and the file to change.
When they cannot find the holder, they print one line with the `port` and the file to change.
Each line is a note, not an error.

To use different `ports`, change these three positions in `~/.local/share/muninn-monitoring/`:

- `--web.listen-address` in `prometheus.args`.
- `url` in `provisioning/datasources/muninn.yaml`. It must have the Prometheus `port`.
- `http_port` in `grafana.ini`.

The installer keeps these three files.
Then do hand step 1 again, and start the two Homebrew services again.
Without step 1, Prometheus keeps the earlier `port`.

With monitoring off, an install adds no file, no service and no listener, and it shows no `brew` question.
An install that turns monitoring off stops `com.muninn.metrics` and removes its plist.
It also removes `alerts.json` and `monitoring.on`.
It keeps `~/.local/share/muninn-monitoring/` and the Homebrew packages.
A rollback puts back the monitoring condition from before the run. It does not change the folder `muninn-monitoring`.

## Merging a bundle

`muninn import DIR --merge` adds the data of a bundle to the store. It keeps all local data and exits 0.
Run `muninn export --to DIR` first as a copy of your own store. The merge makes no copy. It is one SQLite transaction, so an error changes nothing.

`--label TEXT` replaces the label of that `origin`. The merge also works on a new or missing store.
The merge takes the writer lock. A held lock gives exit 3 with `busy`.
It checks the manifest, the file names and the SHA-256 of each file before a change.

A bad bundle gives exit 2 with `bundle_invalid`. A bundle of the local store gives exit 2 with `bundle_is_local`.
A bundle with a newer schema gives `bundle_invalid`. A marked schema 2 or schema 3 bundle gives `bundle_invalid` with `release`.

Muninn upgrades a schema 4 bundle on a private temp copy in the data home. Muninn removes the copy at the end, also after an error.
The merge reads and changes no settings file. The tool output switch has no effect on the merge.

Answer fields: `origin`, `label`, `files`, `added`, `removed`, `scopes` and `counts`.
`added` has the counts `sources`, `events`, `raw_lines`, `knowledge`, `tombstones` and `scrub_records`.

`removed` has the count `events`. `scopes` has the counts `mapped` and `new`. `counts` is as for the plain import.
The answer and the call log hold no transcript text. The call log holds no label.

A second merge of the same bundle adds nothing. A newer export of the same `origin` adds only the new data.
The key of a source is `origin`, provider and thread id.
Thus the same thread id on the two sides gives two sources.

Other `origin` values in a bundle keep their ids and labels.
The merge skips rows that have the `origin` of the local store.
A tombstone of the bundle removes the matching events of its `origin` and counts them in `removed.events`.

A tombstone of one `origin` does not block or remove events of a different `origin`. This also holds for `ingest --full`.
The merge keeps scrub records. A scrubbed text stays scrubbed, also in `open --raw`.
If the sender of the bundle erased a message after an earlier merge, a new merge also changes the raw lines that repeat it.
The merge does not replace a line that the store has.

The merge maps each scope in this sequence. A local git scope with the same remote URL of `origin` comes first.
Then it uses a local scope at the same path in the local home folder. After that, it uses a local scope with the same key.
If Muninn finds none of these, the scope keeps its key, and the merge adds an alias row. Two URLs match after Muninn trims spaces, a last `/` and a last `.git`, and lowercases them.

## Origins

Each source, event, knowledge entry, tombstone and scrub record has an `origin`. The local store has the `origin` and label `local`.
The `origin` of a bundle is the first 12 characters of its store id.
A bundle from an older release has no store id. Its `origin` is the first 12 hex characters of the SHA-256 of the manifest `home`.

A ref, a session or a knowledge id of imported data ends with `@ORIGIN`. A ref with no `@` names only local data.
`origin` and `origin_label` appear on search hits, tool output hits and knowledge entries.
`origin` appears on `sessions` items and on `know list`, `know search` and `know show`.

`search --origin ID_OR_LABEL`, `know list --origin ID_OR_LABEL` and `know search --origin ID_OR_LABEL` give only the data of that `origin`.
The value is an `origin` id or a label. The id comes first.

An unknown value or a label of two `origin` values gives exit 2 with `bad_origin`.
The field `known_origins` of that error lists the id of each `origin`. `local` is always correct.
The plain text of `search` names the label of each imported hit.
`muninn origins` lists all `origin` values.

SessionStart and `know context` show the imported knowledge of a matching project, with no new command and no setting. UserPromptSubmit adds no memory text.
The imported part comes after all lines of the local block, before the closing frame line.
One frame line says that these items are guidance of a different person. It is not guidance of the local user.

Each imported item shows its full id with the `@ORIGIN` end and the text `from LABEL`.
The label passes through the same cleaning as other recorded text, so it stays on one line.
Imported knowledge matches when one of its source events has the scope of the current project.
It goes through the same eligibility checks as local knowledge, with the recorded scope of the item.

The imported part uses only the bytes that stay below the block limit.
Muninn does not show an item that does not fit, and does not cut it.
With no matching item, the block is the same as before.
To remove it, run `muninn erase --origin LABEL --yes`.

Learning does not use imported events. `learn request --session` of an imported session gives exit 2 with `source_not_local`.
An imported source has the status `missing`. `ingest`, `ingest --full` and `rebuild` keep all imported data.

`--origin TEXT` takes an `origin` id or a label. The id comes first.
A label of two `origin` values gives exit 2 with `origin_ambiguous`.
An `@ORIGIN` end that differs from `--origin` gives exit 2 with `origin_mismatch`.

`--origin` also limits the other selectors.
With `--match` it limits the match to the data and the knowledge of that `origin`.
With `--session` or `--event` it names data of that `origin`.
With keep selectors it removes each session of that `origin` that no keep selector names.

`muninn erase --origin ID` is a dry run and changes nothing. With `--yes`, it removes all data of that `origin`.
This includes its tombstones, its journal entries and its scrub records. A subsequent merge of that `origin` adds the data again.

`erase --origin local` gives exit 2 with `origin_local`. An unknown `origin` gives exit 2 with `origin_unknown`.
`erase --event` and `erase --session` accept a ref or a session that ends with `@ORIGIN`.

A local erase of imported data writes tombstones with the `origin` of that data. A subsequent merge does not add it again.
A local `muninn scrub` acts on all `origin` values.
If a different process reads the store for longer than five seconds, `muninn scrub --yes` exits 3 (`busy`) and changes nothing.

## Erase in a bundle

`muninn erase --bundle DIR` works on the store of an export bundle. It does not open or create the live store and takes no writer lock.
The procedure to give a colleague one subject is: export, erase in the bundle, then give the bundle.

```sh
muninn export --to DIR
muninn erase --bundle DIR --keep-scope /path/to/project --dry-run
muninn erase --bundle DIR --keep-scope /path/to/project --yes
```

The remove selectors `--session`, `--event` and `--match` work in a bundle with the same meaning as on the live store.
A short id of `--session` and `--keep-session` follows the rule of the live store in the bundle store. See "Session ids of `muninn erase`".
A full-shape id with no session and no tombstone in the bundle also gives exit 0 and `"note": "no_stored_session"`.
`--origin` reads the `origin` values and labels of the bundle store.

The keep selectors keep full sessions and remove each other session. They do not follow fork families. The keep selectors together keep the union of their sessions.

`--keep-scope SCOPE` names the sessions with an event in a matching scope.
A scope matches when its key or path equals SCOPE or the resolved path of SCOPE.

`--keep-session ID` names one session.
`--keep-match TEXT` names each session with an event that has TEXT in its text.
TEXT must have a minimum of four characters.
Keep selectors need `--bundle` or `--origin`. They do not mix with `--session`, `--event` or `--match`.

The erase removes the sources, events, texts, raw lines and full-text rows of removed data. It removes the learning rows of each removed thread and the decision rows of removed requests.

It removes each `scope` row and `scope_path` row that no kept event uses. The `remotes` of `manifest.json` keep only the scopes that stay. Thus the bundle holds no path or remote URL of a project with no kept event.
A knowledge entry goes with all its rows if its citations point only to removed data. In keep mode, it goes if no citation points to a kept session. With `--match`, it also goes when its text holds the match.

A knowledge entry stays if it cites a kept event. Muninn removes the excerpt for each citation to removed data.
The erase writes no tombstone into the bundle, so the receiver gets no list of removed content. It removes each tombstone row and journal line of a removed session or thread. In keep mode it removes each one that names no kept session and no thread of a kept session.

A bundle store of schema 4 becomes a schema 5 store. The new store file has mode 0600. A journal with no line left goes from the bundle and from the `files` of the manifest.
The erase writes the new SHA-256 of each changed file into `manifest.json`, and `muninn import DIR` accepts the bundle. An error before Muninn replaces the files leaves each bundle file as it was.

Without `--yes`, or with `--dry-run`, nothing changes and the answer has `dry_run: true`. Without `--yes` and `--dry-run`, the answer also has `note`.
The answer has `dry_run`, `mode` (`keep`, `session`, `event`, `match` or `origin`), `bundle` (the absolute path), `removed` and `kept_sessions`. It also has `scrubbed_lines`.

An erase with `--session` also has `session` with the full id.
An erase that is not a dry run also gives `residue`.
It is 0, or the list of bundle files that hold removed text. The list also has `raw_line:N`, as in the live store.

`removed` has the counts `sessions`, `sources`, `events`, `raw_lines`, `knowledge`, `tombstones` and `journal_lines`. A dry run gives the same counts as the run with `--yes`. In a bundle, a dry run only counts with SELECT queries and changes no file.
The answers and the call log hold counts, codes, ids and paths only.

Errors, all with exit 2 and no changed file: `selector_missing`, `selector_conflict`, `keep_needs_bundle_or_origin`, `keep_scope_unknown`, `keep_session_unknown`, `keep_match_short`, `keep_nothing` and `bundle_invalid`. `bundle_invalid` means that the manifest, a SHA-256 value or the store fails its check.
The session id errors `ambiguous_session`, `keep_session_ambiguous`, `unknown_session` and `session_id_too_short` also have exit 2 and change no file.

## `muninn erase`

Select one session, one event locator, or a literal match.
The match has four characters or more without the whitespace at the ends.

`--match` searches event text and governed knowledge content, conditions, claims, source excerpts and unresolved content.
It also examines the archived raw lines, also for the text in escaped JSON format.
Erase removes a line that matches only there as a full line.

A provider can write one message in two or more lines, and Muninn makes an event from only one of them.
Erase also removes each line with no event that holds only erased text, in the same thread and in its forks. `lines` counts these lines, also in a dry run.
If Muninn learned from a part of the chat with such a line, the memories from that part go too. Each memory that Muninn links to them also goes. `knowledge` counts them, also in a dry run.

A line with no event can also hold other text, for example the summary of a long chat. Erase keeps that line and changes only the erased text in it to `[scrubbed]`.
It does the same in the `last-prompt` lines of Claude Code. They hold approximately the first 200 characters of a prompt, with a space for each line end.

`scrubbed_lines` counts the changed lines, also in a dry run and with `--bundle`. No memory goes because of them.
Erase makes `scrub` records for these lines, so a new read of the file changes the same text again. In a bundle it makes no records, because a record tells the receiver that text is gone.

If a different event of the thread has the same text, these lines do not change until you erase that event too.
If a different message starts with the same words as a cut prompt, that `last-prompt` line also stays as it is.

While a chat is open, the provider can write an erased message again. Examples are a `last-prompt` line and a summary of the chat.
Erase records the hash of the message and of its `last-prompt` text. Thus, if a new line has no event, Muninn changes that text to `[scrubbed]`.
If an earlier event of the chat has the same text, the new line stays as it is. An earlier prompt with the same first 200 characters also keeps its `last-prompt` line.

`ingest --full` and `rebuild` read all lines again, and they use only the earlier events. Thus they can change a line that comes before the first kept message with that text, also if the erased message comes after it. The kept message stays complete.

Erase cannot find the text in a new message that quotes it. It also cannot find it in a new chat that Claude Code copied from this chat, because the copy does not name its parent.
If a fork has the text after its own first message, erase keeps it as a new message. To remove the text from these positions too, use `--match`.

Erasure follows `support` links and review-read links through earlier revisions.
Erasure withdraws affected guides, clears explanations and fences affected requests.

Erase also clears candidates, decision revisions and pending decision locators. Thus nobody can show or apply an erased candidate.
IDs, statuses, digests and timestamps stay for audit.
Removed text does not go into the call log.

Erasure takes the writer lock.
If a poller pass is active, erasure exits 3 (busy).
If a different process reads the store for longer than five seconds, erasure also exits 3.
The `note` of the answer then says that this run changed nothing and recorded nothing. The text stays in the store, so run the command again.
If Muninn cannot take back a recorded erase, the answer is exit 4 and its `detail` says so.

If a crash stops a recorded erase, the poller completes it in its next pass. If a read or a different writer has the store then, the poller tries again in each subsequent pass.
A missing database exits 4 with `store_unavailable` and creates nothing.
A dry run changes nothing.

Muninn writes tombstones before a content scrub, and replays them in the next poller pass or at the next start.
Event content tombstones are plain SHA-256 tags (`ev2:`) of role and text. They apply to fork replay. Muninn has no secret key.

Provider transcripts and kept archives stay unchanged.
The answer lists kept archives as `residue` and in `aside_files`, with the literal removal command in `aside_remove`.
`vocab` and `residue` report bounded checks, not proof that all text is gone, and nothing about copies held by providers.
If Muninn cannot read a file in this check, `residue` lists it, because the file can hold the text. This also applies to `erase --bundle` and `muninn scrub`.

SQLite can keep removed text in empty space of the store file. If the check finds erased text there, the command does the work of `muninn compact` and looks again. This adds 0.5 to 5 minutes for a store of 4.8 GB, and other commands cannot read the store in that time.

If the disk is too full or a read is active, the erase is complete, but `residue` lists `muninn.sqlite`. `residue_note` then gives the reason. The poller clears the empty space at a quiet time. The user has nothing to do, but a full disk must get free space first.
If `residue` lists `muninn.sqlite` with no `residue_note`, a table that stays holds the text, for example as a folder name. `muninn compact` does not remove it.

If an erase stops before it answers, the next poller pass completes it. The poller also clears the empty space, at a quiet time.

The poller clears the empty space after each erase, `scrub` and import. It waits until no chat has changed for 10 minutes, but not longer than one day while it runs. Then it does the work of `muninn compact`. Other commands cannot read the store in that time.

If the poller cannot do the work, it tries again after 10 minutes or more.

`muninn scrub` also looks for text in empty space and clears it. The poller does not complete a `scrub` that stops. Run the same `scrub` again. The poller clears only the empty space.

When archived raw lines hold erased text after the erase, `residue` also lists `raw_line:N` with their count.
N counts each raw line that no kept source has. In the same thread and its forks, it also counts each raw line with no event that holds the full text of an erased event. The start of that text, with 48 characters or more, counts too.

`raw_line:N` counts a text of fewer than 48 characters only if the text is a full JSON value of the line. Thus it does not report such a text in a longer value. A folder name or a file path does not count.
A value that is the text of a kept event, or its start, does not count.

One erase removes or changes these lines, so `residue` has no `raw_line:N` after a usual erase.
Erase does not change a text of one word in an unknown field, because the word can be a name or a type. `residue` then lists that line.

A raw line with a kept event can contain the erased text. That text stays, and `residue` does not list it. `--match` removes it too.

Erase looks for the start and the end of a maximum of 50 erased texts, plain and in escaped JSON format. `needles` is the number of these texts that no kept data holds.
It does not look for a text of fewer than 12 bytes, and it does not report a leftover of such a text. It looks for a compressed copy of only five erased raw lines.

A kept text can have the same first 48 bytes as an erased text. Then erase does not look for the start and the end of the erased text in the files.
Exit codes: busy 3, hot journal or unavailable store 4, bad arguments 2.

### Session ids of `muninn erase`

`--session` and `--keep-session` accept a full session id or a short id. A short id is the start of a full id, as `muninn search` shows it.
The lookup is the lookup of `muninn session`. An `@ORIGIN` end or `--origin` limits it to the data of one `origin`.
A full id is a lowercase UUID, with or without an `@ORIGIN` end. A short id has a minimum of 8 characters before the `@ORIGIN` end.

Muninn reads a `--session` id in this sequence:

1. An id that equals a stored session id names that session.
2. A full id with no stored session erases as before. It writes the session tombstones, and the exit code is 0.
3. An id of fewer than 8 characters gives `session_id_too_short`.
4. A short id of one session names that session. A short id of two or more sessions gives `ambiguous_session`. A short id of no session gives `unknown_session`.

For `--keep-session`, the errors are `session_id_too_short`, `keep_session_ambiguous` and `keep_session_unknown`. A full id with no stored session gives `keep_session_unknown`.
These errors have exit 2, also in a dry run. Then no event goes, and Muninn writes no tombstone.

The answer of `ambiguous_session` and `keep_session_ambiguous` has `matches`. It is the sorted list of each full id that the short id fits. An id of imported data ends with `@ORIGIN`.
A tombstone does not fit a short id.

The answer of `--session` has `session` with the full id, also in a dry run.
The answer of a keep erase in the live store has `keep_sessions`. It is the sorted list of the full ids that `--keep-session` names.

A full id with no session and no tombstone gives `"note": "no_stored_session"`, also in a dry run. These tombstones stop a subsequent ingest of that chat.
`--event` accepts the start of a thread id. A thread id start of no thread or of two or more threads gives exit 2.

## `muninn scrub`

TEXT has four characters or more without the whitespace at the ends. If not, the command exits 2.
A dry run counts what holds TEXT and changes nothing.

`--yes` changes TEXT, plain and JSON-escaped, to `[scrubbed]` in event texts, archived raw lines, knowledge, learning and decision rows.
The answer has `dry_run`, `texts`, `events`, `raw_lines`, `provider_files`, `aside_files`, `aside_remove` and `knowledge_rows`.
A run with `--yes` adds `residue`. It names what holds TEXT after the run, or it is 0.

A `last-prompt` line of Claude Code holds only the start of a prompt. `scrub` also changes the part of TEXT that is there, and `raw_lines` counts the line.
If the prompt is not in the store, that part must have 48 characters or more.
If a message without TEXT in the same chat has the same start, the line stays as it is. That message keeps these words, and the line can be its copy.

The `scrub` records keep line hashes, offsets and the SHA-256 of TEXT. They do not keep TEXT.
A new read of the same line or saved file applies the same spans, and `rebuild` keeps the records.

Provider transcripts and saved tool output files do not change. The answer lists them in `provider_files`.
The command takes the writer lock. The call log holds counts only.

## `muninn tool-output`

The file `tool-output.off` in the data folder turns off new `tool_output` events.
The command makes or removes it. The installer asks "Keep full tool output? [Y/n]".
Events in the store stay. The raw line archive keeps all lines.

## `muninn stats`

| Field | Meaning |
|---|---|
| `sources` | Counts for each `provider/root/thread_class/status`, with status `active` or `missing`. |
| `events` | Counts by `event` type. |
| `events_by_provider` | Counts by provider. |
| `flags` | `marker` means text looked like an injected block. `replay` means a fork replays history. `redacted` and `truncated` count rows that older stores hold. |
| `distinct_texts` | Event texts in the store. Events with the same text share one. |
| `raw_lines` | Archived raw transcript lines. Equal lines share one. |
| `skipped_lines` and `issues` | Lines that were not parsed: `line_too_large`, `invalid_json`, `too_deep`, or `not_object`. |
| `other_threads` | Unrecognized threads by `reason`. |
| `knowledge` | Counts by durable `state`: `active`, `withheld`, `retracted`, or `erased`. |
| `evidence` | Counts by `state`: `live`, `changed`, or `erased`. |
| `tombstones` | Counts by level: `session`, `thread`, or `line`. |
| `db_bytes` | File byte count. |
| `db_space` | `page_count`, `freelist_count`, `page_size`, and `free_ratio`. |
| `install_sha` | Installed commit identity. |
| `classifier_version` | Current classifier version. |
| `hash_mismatches` | Open-time line hash errors seen in the call log. |

`last_pass` has `last_pass_at`, `duration_s`, `files_changed`, `events_added`, `skipped_files`, `unreadable_files`, and `last_error`.
It also has `failed`, `errors`, `busy_skips`, `index_age_s`, `poller`, and `alive_age_s`.
`last_error` is the class name from the last pass with an error.
The poller's next good pass makes it null.

`alive_age_s` counts seconds since the last alive timestamp during an active pass.
It is null between passes or without a usable timestamp.
It increases if the poller stops during a pass and does not start again.

`reread` has `pending` and `of`.
`reread.pending` counts active sources read with an earlier classifier version.
`reread.of` counts all active sources.
They show the one-time re-read after a classifier change.
The pending count usually falls to 0.

A source with an unsuccessful or skipped read stays pending.
Examine `last_pass.failed`, `unreadable_files`, and `skipped_files` as invocation `attempt` totals, not counts of unresolved sources.
Those totals can include sources repaired subsequently.

`--usage` adds `usage` for each session: `calls`, `errors`, and `last_ts` for Muninn calls seen in transcripts.
It also adds `usage_totals` for each provider.
This is different from measured worker `usage` below.

`stats` always reports `ai_commands`, the muninn commands of each AI session in the two call logs.
It has `sessions_total`, the number of sessions with one or more commands.
It has `sessions_with_lookups`, the number of sessions with one or more lookups.
It has `sessions_without_lookups`, the number of indexed AI sessions with no lookup in the call logs.
It also has `sessions`, with 20 entries at the maximum, the newest command first.
Each entry has `actor`, `commands`, `lookups`, `by_command` and `last_at`.

A lookup is a command that reads knowledge or session text.
These are `search`, `open`, `quote-check`, `sessions` and `session`.
`know list`, `know show`, `know search`, `know context` and `know unresolved` are also lookups.
Other commands, such as `stats`, `doctor` and a bare `know`, are no lookups.
`by_command` gives the count for each logged command name of the session.
The sum of its values equals `commands`.

Hook lines are not commands, and failed commands count.
Subagent commands count for their session.
An actor with no single matching indexed session stays as the log has it.

`sessions_without_lookups` counts each indexed `claude` or `codex` session with a `primary` source one time.
Cursor sessions, subagent sources, guardian threads and fork replay threads make no session of their own.
A session counts only when its newest transcript change is at or after the oldest call record.
An older session has no record in the logs, so it does not count.
With no call record, the count is 0.
The answer gives only the number, and no id of such a session.

A command from a plain terminal has the actor `user`, so it counts for no AI session.
A command that you type in the shell of an AI session counts for that session.
`ai_commands` leaves out learning runs.
Their log lines have `learning`.
A denied log write lowers the other `ai_commands` counts, and it can increase `sessions_without_lookups`.
An example is the Codex sandbox.

`stats` always reports `start_ratings`, the ratings that AI sessions give to their start memories.
A rating is a line `Memory K_<id>: useful`, `noise` or `uncertain` in a reply of the session that got the start block.
It has `sessions_limit`, `sessions_read`, `sessions_unresolved`, `by_provider`, `by_memory` and `unresolved_by_provider`.
`sessions_limit` is 50, because the count reads the 50 sessions with the newest start blocks.
`sessions_read` is the number of sessions that the count read.

`by_provider` has one entry for each provider, and `by_memory` has one entry for each memory ID.
Each entry has the four counts `useful`, `noise`, `uncertain` and `unassessed`.
A count is a number of start-block items, and one item is one memory ID in one session.
`unassessed` means that no reply of the session has a rating line for the item.
`sessions_unresolved` counts the read sessions with no single matching indexed session.

The items of such a session are not in `by_provider` or `by_memory`.
`unresolved_by_provider` gives the count of these items for each provider.

`start_ratings` has counts and memory IDs only.
It has no reply text, no reason text and no session name.

`stats` always reports `retrieval_outcomes` from the same call-log window.
It has `window_lines`.
`search` has `calls`, `zero`, `outside`, and `noterms`.
`hook_prompt` has `calls`, `zero`, `outside`, and `floor`.

The calls without `stages` count in `calls` only.
These counters are facts, not proof of a miss.

`review` is a schema-1 `ReviewStats` object with content-free counts.
`admission.enabled` is `true` when learning is on.
`requests_by_state` and `calls_by_state` count durable rows.

`oldest_pending_age_seconds` covers pending and waiting requests.
`last_progress_age_seconds` covers the newest try update.
The two values are nonnegative or null.
`eligible_records` and `completed_records` count indexed prompt and reply records, deduplicated by provider, thread and line.

Only success receipts (also no-change receipts) with current indexed provenance count as completed.
`unresolved_items` counts open items.
`usage` sums reported per-call usage, and unknown parts stay null.
`observed_enqueue_busy` counts kept `review_enqueue_busy` log records of earlier releases, and `busy_count_complete` is always `false`.
Stats read no transcript, so these numbers come from the index and not from a live check.

## `muninn doctor`

Answer: `ok` (`true` when no error-level check is `false`) and `checks[]`.
Each check has four fields:

| Field | Meaning |
|---|---|
| `check` | The check's name. |
| `ok` | `true` means the check passed. `false` means it was unsuccessful. `null` means it could not be checked. |
| `level` | `error`, `warn`, `info`, or null. An error-level `false` makes the full answer `ok: false` and exit 1. Warnings and information do not make the run unsuccessful. A null level means unverified. |
| `detail` | A short string with the meaning given below. Empty when there is nothing to add. |

A null `launchd_job` result does not prove that the service runs.
It reports constant codes when observation fails: `launchctl_unavailable`, `launchctl_pid_unavailable`, `process_inspection_unavailable`, `process_inspection_timeout`, `process_inspection_failed` and `process_pid_unverified`.
When `launchctl print` times out or fails, the result is `false` at error level, with `launchctl_timeout` or `launchctl_failed`.
Each native command has a 60 second limit, and Muninn reports no native message or command line.

Exit 0 means that doctor found no error. It does not mean that all checks finished.
When `quick_check` is `null` and no error-level check is `false`, the full answer has `ok: null`, exit 0 and a `note` that says so. A different `null` check does not change the full answer.
If doctor reports a stopped service, start it with the system service manager.
Doctor does not stop a service or change data files.

For its long checks, doctor takes the writer lock for some milliseconds and makes a copy of the store. The copy shares the disk blocks of the store and has a name for some milliseconds only. Thus doctor does not stop the poller, a hook or a search.
If the computer stops doctor in these milliseconds, a copy stays in the data dir. The next `doctor`, `erase`, `scrub` or start of the poller removes it.

Each `erase`, `scrub` and `import --merge`, and each start of the poller, stops the check and waits until the copy is closed. Thus the copy keeps no removed text.
Without a copy, doctor does not do the long checks. Then `quick_check` is `null`, and one `null` line `review_health` replaces the learning checks. `detail` gives the reason:

- `stopped before the end`, or `BusyError`: a different command changes the store. Run `doctor` again after that command.
- `OSError` or `PermissionError`: doctor cannot write to the data dir, or the volume is not APFS. An example is a sandbox that permits only reads. Do not run `doctor` again there. Run it in a usual terminal.
- `journal mode`: see the `journal_mode` check.

| Check | Level | Satisfactory when | `detail` |
|---|---|---|---|
| `data_dir_mode` | Error | The data dir is mode 0700 | Its mode, or `absent` |
| `file_modes` | Error | No data file is readable by group or others | Names of loose files |
| `unexpected_files` | Error | Only known files are in the data dir | Names of stray files |
| `unowned_journal` | Error | No crashed writer's journal is lying around | Explanation |
| `store_readable` | Error | The database opens read-only and has the right schema | The refusal message if not, such as `store format marker missing` or `cannot read the store (SQLITE_BUSY)` |
| `quick_check` | Error | SQLite's `quick_check` read all of the store and says `ok`. `null` when it did not start or did not end | Its first 80 characters, an SQLite error name, or `not checked:` and the reason |
| `journal_mode` | Error | SQLite journal mode is `delete` | The mode |
| `fts_secure_delete` | Error | The two full-text indexes have `secure_delete` on. | None. |
| `missing_sources` | Info | Always | Count of indexed files no longer on disk |
| `other_threads` | Info | Always | Count of unrecognized thread types |
| `reread` | Info | Always | `N of M`: active sources to be re-read after a classifier change. Examine `failed_sources` and `stats` `last_pass.unreadable_files` as `attempt` totals, not different or unresolved source counts |
| `db_size` | `warn` | The database is below 20 GiB. | Its byte count and the threshold. |
| `db_free_space` | `warn` | Free pages are below 25% or below 64 MiB. | Free byte count and ratio. The poller gives the space back to the disk at a quiet time. |
| `writer_secure_delete` | Error | Writer connections turn `secure_delete` on. | None. |
| `heartbeat` | Error | The poller finished a pass, or an active pass stamped `alive_at`, in 3 intervals (`poller: ok`) | `index_age_s` |
| `failed_sources` | `warn` | No ordinary source read `attempt` had an error during the last completed invocation. | Unsuccessful read `attempts`, with duplicate `attempts` and possibly subsequently repaired sources. Missing Git lookup facts do not count. The SessionStart block also reports these `attempts`. |
| `poller_error` | `warn` | The last poller pass did not end in an `exception`. The poller's next good pass clears it, a manual `ingest` does not | The `exception` class name only |
| `unreadable_files` | `warn` | No transcript open `attempt` had an error during the last completed invocation. | Unsuccessful open `attempts` because of permissions, with sources that could succeed subsequently. A vanished file does not count. The SessionStart block also reports these `attempts`. |
| `aside_files` | `warn` | No historical unreadable stores or kept recovery copies stay | Names of kept store artifacts. Examine the actual reported paths |
| `upgrade_snapshot` | `warn` | No kept pre-upgrade recovery archive exists. | Names of kept `muninn.sqlite.pre-upgrade-*` files, with `muninn.sqlite.pre-upgrade-schema4`. Upgrades without an error keep them. Keep them until the user checks recovery and retention needs. They can contain transcript text that `erase` cannot scrub. Do not replace newer data with them. |
| `release_leftovers` | `warn` | No `.pruning-*` release directory is left in `~/.local/lib/muninn` | Their names |
| `launchd_job` | Error | On macOS, launchctl reports one positive PID and a completed PID-only `process` query agrees. Unavailable inspection reports `null`, not success. | Checked PID or a constant observation code above. |
| `roots_readable` | Error | Each provider root that exists is readable | Names of blocked roots |
| `roots_present` | Info | Always. | Names of provider roots that are not on disk. |
| `recall_mode` | Info | Always. | The prompt recall mode: `advisory` or `off`. The file `recall.off` gives `off`. With no `recall.off`, the mode is `advisory`. |
| `monitor_alerts` | `warn` | Monitoring is off, or `alerts.json` has no active alert code. | `off`, or the active codes in the sequence of the rules, joined with `,`. A file older than 5 min gives `monitor_stale`. A missing or broken file gives `null` with `alerts_unreadable`. |
| `metrics_job` | `warn` | Only with monitoring on. The `com.muninn.metrics` service passes the same steps as `launchd_job`. | The same values as `launchd_job`. |



`Review` diagnostics use the same four-field check contract:

| Check | Level | Meaning of `detail` |
|---|---|---|
| `review_health` | `warn` | `not checked:` and the reason. This line replaces the other lines when doctor has no copy to read |
| `review_backlog` | Info | Durable pending and waiting `request` count |
| `review_admission` | Info | `open` when learning is on, `closed` when it is off |
| `review_config` | `warn` | Attempt-history count with that finite error code |
| `review_process_deadline` | `warn` | Recorded deadline errors, or unfinished review runs after the deadline with an open call |
| `review_commit_delay` | `warn` | Requests marked `running` after the deadline, with no open call |
| `review_cancel_delay` | `warn` | Cancelled requests after the deadline with unfinished review runs |
| `review_abandoned` | `warn` | Review runs recorded as abandoned |
| `review_coverage_gaps` | `warn` | Eligible records without a success receipt with current matching provenance |
| `review_capture_gaps` | `warn` | New indexed records after the eligible cursor, or eligible records without checked admission provenance |
| `review_erasure_intent` | Info | A `tombstones.jsonl` journal exists. Muninn does not check its consistency. |

These checks do not prove provider access, scanning or learning success.
Capture-gap counts do not identify refusal causes.
Do not increase limits or replay history only to clear a count.

## Per-prompt retrieval modes

### Start ratings

A SessionStart block that shows items asks for the rating line of an item in the reply that uses it:
`Memory K_<id>: useful/noise/uncertain — reason`.
`know context --page` does not make this request.

With a very small byte limit, the block can be without this request.
This is a model `assessment`. It does not guarantee a correct result.
`muninn stats` counts these lines in `start_ratings` (see `stats`).

The call log of a start block has `knowledge_ids`, the shown memories.
Knowledge IDs use `K_` UUIDs.
No query text or fingerprints enter the prompt-hook call log.

### Switch behavior

**Function.** The prompt hook (`muninn hook prompt`) has two modes, advisory and off.
It does not add memory text or earlier chat text to a prompt.
In all modes, it opens no database.

When `recall.off` exists, the prompt hook prints `{}`.
With no `recall.off`, ordinary prompts receive the static `<muninn-retrieval>` instruction.
The file `recall.advisory` and no file give the same result.
Empty prompts, slash commands and subagent prompts print `{}`.
`MUNINN_HOOK_DISABLE=1` silences all hooks.

The static instruction names two searches that the model runs on demand when project history is necessary.
For recorded decisions, preferences and rules, it names `muninn know search`.
`K_` IDs go through `muninn know show --proof`.
For what earlier sessions said, tried or built, it names `muninn search`.
Use `--kind prompt` for what the user said or `--kind reply` for assistant reports.

Refine or widen as necessary.
Open `original` refs before using earlier claims.

`E_` IDs are not open refs.
Missing related `evidence` must be reported as unknown.

This instruction does not run `search`.

Checked SessionStart refreshes use `startup`, `resume`, `clear` and `compact` `events` in Claude and Codex.
They make accepted notes and a compact guide index as untrusted data.
Claude receives up to 4,000 bytes.
Codex receives up to 2,800 bytes.

The block keeps the frame, the usage line and the search and open lines.
The memories are one numbered list between two bars of `▓`:
a header `▓ MUNINN MEMORY · <scope> · <shown> of <total>`, each memory's text wrapped at 70 characters with a `When:` line for conditions, then one code line `▓ <n>: <K_ID>` for each memory.
A guide shows its title.
The bar is as wide as the longest line, from 20 to 72 characters.
The block has no item type, revision, scope JSON, citation IDs or expiry.

This read-only startup context does not make a learning policy necessary.
The sequence is decisions and preferences, then constraints and procedures, then facts and other notes, then guidance titles.
Each group shows the newest first. Global memories use the same sequence.

Muninn takes memories in sequence until the next one does not fit. That one starts page 2.
A memory larger than a full page shows `memory too long: run muninn know show K_ID`.
When memories are left out, a footer points to the next page.
Codex adds `--provider codex` to it.
The footer is:

```text
▓ <k> more memories. To find the ones for this task, run `muninn know search "<words>"`; for the next page, run `muninn know context --page 2`
```

The `usage` text tells agents to check current revisions and open cited `originals`.

Preview eligibility is not a truth guarantee.
While learning is off (the default), the Claude/Codex SessionStart `systemMessage` is the learning notice.
With learning on and shown memories, it is one line with counts and no memory text or id.
The line is `muninn: the AI got <shown> of <total> memories. To see them: muninn know context`.

With learning on and no shown memory, it tells omitted knowledge apart from no eligible knowledge.
The status's content is not logged.

**The alert line.** With monitoring on, the two hooks read `alerts.json`.
An active alert gives the line `muninn alerts: <codes>` in `systemMessage`.
An example is `muninn alerts: poller_stale, hook_slow`.

The line holds only rule codes. It holds no memory text and no id.
The codes come in the sequence of the rules. Muninn drops each unknown value.

A file older than 5 min gives only `monitor_stale`. Its codes can be out of date.
A missing, broken or linked file gives no line. The hook exits 0 at all times.
SessionStart puts the alert line first, then the status line.
With no block text, SessionStart gives only the alert line.

The prompt hook adds the alert line also when recall is off.
`MUNINN_HOOK_DISABLE=1` gives `{}` at all times.
With no active alert, the output of the prompt hook does not change.
Claude Code and Codex get the line. Cursor gets no line from a hook.
Cursor users read `monitor_alerts` in `muninn doctor`.

End/PreCompact capture admission is different from startup refresh.
Learning must be on. While it is off, the hook stores no window and records no error. Run `muninn learn on` to turn it on.
Muninn acknowledges only a durable `request`.

The hook takes no lock and does not open the store for this. It writes a small file, a note, in `review-pending`. The poller captures the session after its next good pass, then removes the note.

- The next pass usually starts in less than one minute. A learning call stops the passes while it runs, for 10 minutes at most. The note waits for that time too.
- If a read or a different writer has the store, the poller waits 5 seconds before the next try. The note stays.
- If the poller is stopped, the notes wait until it starts again. `muninn ingest` does not read the notes.
- If learning is off, the hook writes no note, and the poller removes the notes that wait.
- A Cursor hook writes the note, then imports the conversation, and the import can be slow. If the import fails, the poller tries it again. It also tries again if the database of Cursor does not have a chat that compacts.

The poller and `erase` touch only files with a name that Muninn gives to a note. If `review-pending` is a link, they do nothing, and the hook logs that the capture was not possible.
A damaged note does not stop the others. The poller removes it and logs `rejected_validation`.
If a different error stops a note, `poller.log` gets one `error` record with the name of the error class. The poller tries that note for one day, then removes it and logs `unavailable`.

A `review_enqueued` record in `calls.jsonl` shows the end of each note:

- `accepted: true`: the poller did the capture, and the learning request is in the store.
- `accepted: false` and no code: there were no new lines to learn.
- `error_code: source_unavailable`: Muninn has no such primary session. This is usual for an empty session or a subagent. It is not a loss.
- `recovery_gaps`: the capture was not possible, or there was no room for the note. Muninn does not try this event again.

Subsequent recovery can capture subsequently indexed content, not prove the missed `event` or cutoff.
The poller also looks for sessions that no hook gave to learning, for example after a crash of the provider. This is the catch-up. Its rules are:

- It uses only a session that got no new lines for an hour. A session that runs stays with its hooks.
- A session counts as history if its first dated `event` is before learning started. Muninn learns from its subsequent lines.
- A session that was in the store before the first catch-up of this release stays with its hooks. `catch_up_since` in `status.json` holds that time.
- When it cannot use a session, it tries again after an hour, or when the session has new lines.

The catch-up writes these records to `calls.jsonl`. They hold no session id:

- `review_catchup_started`: the catch-up has a new `catch_up_since`. `sessions_left` is the number of sessions that stay with their hooks. A second record of this type shows that `status.json` was not there.
- `review_catchup_history`: a session counts as history. Muninn does not learn from the lines that it has at that time.
- `review_catchup_refused`: Muninn has no such primary session, or cannot read it. There is one record until the session has new lines or the poller starts again.

Other Cursor chats wait for the next native import or explicit full index.
A recovery `gap` is not proof of coverage.
Cursor startup uses its native `sessionStart` envelope (`additional_context`).

Context on resume or after compaction stays unproven.
Explicitly run `muninn know context` after continue or compaction.
Context injected cannot be retracted.

**The install asks for the mode.** Each install, `--fresh` or `--upgrade`, shows the mode and asks: `[a]dvisory or [o]ff`.
The default of the question is the mode that is there. A new install has the default advisory.
The answers `a` and `advisory` select advisory. The answers `o` and `off` select off.

An empty answer or a different text keeps the default.
With no terminal, or with `--check`, the install asks nothing and keeps the default.
If the two files exist, off wins. The install then removes `recall.advisory`.
A failed install puts the two mode files back as they were.

**Rationale.** Automatic recall added text from a different project in a trial.
Muninn removed it on 2 December 2026. Advisory and off stay.
See `docs/adr/0027-prompt-recall-advisory-or-off.md`.

| To | Run |
|---|---|
| Advisory: model decides when a query is necessary | Remove `recall.off`. The install also makes `recall.advisory` (mode 0600). |
| Off: no prompt context | Make `recall.off` with mode 0600. The install also removes `recall.advisory`. |
| Check | `ls ~/.local/share/muninn/recall.off`, or read `recall_mode` in `muninn doctor`. |

Mode files must be 0600, if not `muninn doctor` fails `file_modes`.
Muninn does not read their contents.
The change takes effect on the next prompt.
A new service start is not necessary.

These mode files control the prompt hook only.
They do not block SessionEnd or PreCompact capture.
They do not block an approved learning runner.
Learning runs only while it is on (`muninn learn on`) and its admission checks pass.

If no mode file exists, the mode is advisory.
Learning can continue when its checks pass.

## Files in the data directory

- `muninn.sqlite` is the database. `writer.lock` is the writer lock.
- `status.json` is the poller heartbeat, with counts only. Its `start_ratings` has `at`, `by_provider` and `unresolved_by_provider` of `stats`. A pass counts them again 300 s or more after the time `at`. `last_error` and `last_error_at` give the class and time of the last pass with an error. The next good poller pass clears them. Manual `ingest` does not.
- `review-pending` is a folder (mode 0700) with small files (mode 0600). Each file is one session end or compaction that waits for the poller. A file holds the provider, the event and native fields such as the session id and the transcript path. It holds no chat text. The limits are 1,000 files and 8 KiB for each file. `erase --session` removes the files of the session. If the capture cannot read the data of a file, the file goes away after a day. The time without a poller does not count. After a `scrub`, a waiting note can hold a path with the text until the next good pass. The `residue` of the answer names that file.
- `calls.jsonl` and `calls.jsonl.1` have one allowlisted line for each CLI call: IDs and counts, no text. The log rolls at 1 MiB.
- `poller.log` and `poller.log.1` have poller events with the same limit. Launchd restarts the poller after each exit. Only `launchctl bootout` keeps it stopped.
- `tombstones.jsonl` has erase records.
- `erase.clean` is an empty file. It shows that no erase, `scrub` or import came after the last full cleanup of the empty space. With no such file, the poller clears the empty space and makes the file again.
- `learning.json` holds the four learning settings (see Learning settings).
- `muninn.sqlite.unreadable-*` and `muninn.sqlite.recovery-*` are kept unreadable and rebuild copies.
- `muninn.sqlite.pre-upgrade-schema4` is a private copy (mode 0600) that Muninn writes before the upgrade from schema 4 to schema 5. It does not change after that. To roll back, stop Muninn and replace `muninn.sqlite` with the copy. Muninn does not remove it.
- `muninn.sqlite.pre-upgrade-<sha>` is a private copy that an older release made before an upgrade. The copies can hold erased text that `erase` cannot scrub. `erase` lists them in `aside_files`, and `doctor` warns while they are there. Muninn removes none of them. Remove one by hand after you check that it is no longer necessary.
- `muninn.sqlite-journal` is SQLite's rollback journal. A remaining journal fails `unowned_journal`.
- `recall-review.sqlite` and its journal are files of the removed `recall-review` command. Muninn does not write them. A file from an earlier release can stay, and `doctor` accepts it. You can remove it.
- `alerts.json` comes from `muninn metrics serve`, with mode 0600. It has two keys. `at` is the time of the write. `alerts` is the sorted list of the active alert rule codes, or an empty list.
- `monitoring.on` turns monitoring on. The hooks and `doctor` read only if the file is there. Without it, they ignore `alerts.json`.
- `recall.off` selects the off mode of the prompt hook. `recall.advisory` is a known file that changes nothing. Each must have mode 0600.

Each other file fails `unexpected_files`.
