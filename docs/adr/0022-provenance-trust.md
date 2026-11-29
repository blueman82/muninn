# 0022: Trust owner lines by provenance; Muninn copies the full cited message as proof

## Status

Accepted by the owner on 2026-11-15. Revised and accepted 2026-11-16 (full-message proof,
2,000-byte agent-path cap). It changes the rule ADR 0017:79-80 keeps and supersedes
ADR 0018 :156-176, :192-200; the rest of ADR 0018 stays (section 4).
Section 5 changed with the owner's approval on 2026-11-25.
Installation and live verification stay different checks.

## Context

- Owner text gets `direct_owner` only in command shape (verified, muninn/review_authority.py:40-44,
  :106-110), and decisions need it (verified, muninn/review_candidates.py:58, :86-96, :114-142).
- 2026-11-15 model test: Codex cited the right owner lines in 5 of 5 runs, including
  "i agree" after a proposal; Muninn rejected all (reported by team lead; not reproduced).
- (changed 16 Nov) The 2026-11-15 version bound claims to verbatim sentences. Its
  implementation (branch feat/adr0022-provenance-trust-20261115, muninn/review_binding.py;
  notes at that branch's docs/adr/0022-provenance-trust.md:160-175) showed this is brittle
  (reported by team lead): a list without full stops is one sentence, so one item cannot be
  kept; a run of sentences can drop a condition ("If you are on Windows only. Use cmd.exe."
  binds "Use cmd.exe."); per-claim gap rereads can exhaust the read budget.

## Decision

The model judges meaning and writes the decision text. Code checks only provable facts:
who typed the message, and which messages are the proof. Muninn copies the proof itself.

### 1. Provenance decides owner authority
Trust comes only from the provider's own label (owner decision 2026-11-16, "label only").
An `owner_statement` gets `direct_owner` when: the provider label says a person typed it
(review_authority.py:14-46: Claude `origin.kind == "human"`, a record without `origin` gets
no trust; Codex `provenance.type == "user"` on every content item; Cursor always);
primary thread (review_selectors.py:265-271); the line is indexed as a `prompt` event
(review_selectors.py:289); `injected()` false, including no tool result in the message
(review_authority.py:49-66); no `FLAG_MARKERS` or ChatGPT reference tag in the message
(review_authority.py:69-90). No wording, wrapper or start-word rule decides trust.
Remove the wording checks: `_DIRECT`, `_UNCERTAIN`, comma rule, `_CONTEXT`, `_IMPORTED`,
`_reported`, `_QUOTED`, fence rule (verified, review_authority.py:15-60, :87-110, :134).
Cursor (owner decision 5): bubbles are always `prompt`, so Cursor owner lines are trusted.

### 2. Proof is the full cited field, copied by Muninn (changed 16 Nov)
- The model cites evidence by id only. It copies no text as proof.
- Owner support needs a cited `direct_owner` record whose selector covers the full field
  (`start` and `end` null; verified, muninn/review_evidence_models.py:64-83). A partial
  span gives no owner support. Initial evidence selects full fields (reported, branch ADR).
- The proof is that full redacted field (verified, review_selectors.py:249-257). No sentence
  splitting, no verbatim compare, no redact-before-compare step. The branch's `verbatim`,
  `claim_lines`, `bound` and `_final_sentences` (review_binding.py) are dropped.
- The model's claim text (note `content` and conditions, guide claim text) is the decision
  text, unchecked. These fields exist today (verified, muninn/knowledge_models.py:91-107),
  so the branch's separate `corrected` field (knowledge_models.py:100-123) goes away.

### 3. Agreement replies (changed 16 Nov)
- For agreement, the claim cites the owner reply and the final `assistant_report` directly
  before it (verified, review_selectors.py:102-106, :187-197): same thread, no permitted
  field between. The proof is both full fields.
- Muninn checks adjacency once per (assistant, owner) pair per batch, not per claim. A read
  error, erasure or exhausted budget refuses the pair.
- No "?" rule (owner decision 3). The model judges agreement and writes the decision.
- Scope (decision 4): `allow_global` stays `false` (verified,
  tools/default_codex_policy.json:10; muninn/review_evidence.py:266-269).

### 4. ADR 0018 approvals
The agent records approve, reject or edit in `DecisionIntent.action` (verified,
muninn/decision_models.py:135-153). Code checks: owner reply provenance, full field; the
display record is the final `assistant_report` directly before it, no permitted field
between; the display equals `show_candidate` text (verified, decision_proof.py:353-362,
decision_write.py:178-180); one owner reply backs one decision. Remove `decision_words` equality
(decision_proof.py:351, decision_write.py:177) and the "approved" refusal (:344-345).
Update `owner_instructions` (decision_words.py:19-33) and both `skills/muninn-know/SKILL.md`.

| ADR 0018 reason for the fixed sentence | Kept by |
|---|---|
| Wrong proposal (:156, :190) | adjacency + display equals target |
| Agent, tool or recalled text (:86, :203) | provenance; owner-pasted text counts (risk) |
| Transfer to edited content (:182) | candidate digest and display equality |
| Replay (:313) | `intent_key` UNIQUE (verified, store_decision_schema.py:44) + one reply, one decision |
| Negated or conditional reply (:194-195) | **not by code**: the agent judges meaning (risk) |

### 5. Who sees what (changed 25 Nov, the owner approved it on 2026-11-25)
- Agent and model paths show the stored text. For learned knowledge, that text is one
  clean sentence that the model wrote.
- These paths are session start, `know context`, `know context --page`, `know search`,
  the knowledge in `search`, and recall.
- The full owner message is on request only: `muninn know show --proof K_ID`.
- `know list`, `know show` and the decision views keep their proofs beside the text.
- The learner keeps an item only when its quote is in the cited message. That message
  must be a direct owner message (section 1).
- Code does not compare the sentence with the message.
- The 2,000-byte cap on proofs in agent paths has no use now, because agents get no proof.
- This replaces the 2026-11-16 rule that agent paths show only the proof. The "Open
  question" and the "Agent paths" implementation note below record that earlier rule.

### 6. Versions and digests (changed 16 Nov)
- Result schema digest: no change versus main; no new field (verified, main
  muninn/knowledge_models.py:91-107; muninn/review_json.py:74-76).
- Round schema digest: no change versus main (verified, review_rounds.py:68-72, :82-84).
- Prompt digest: changes versus main. One added sentence: "For agreement, cite the owner
  reply and the final assistant reply directly before it." The branch's verbatim and
  `corrected` sentences are dropped (verified, branch tools/prepare_codex_policy.py diff).
  Owner re-approval at install: accepted (owner decision 2).
- Store, `PROJECTION_VERSION`, `Authority` values, `allow_global`: no change.

## Implementation requirements (changed 16 Nov)

1. Owner trust uses only the provider's label (Claude `origin.kind` `human`; Codex
   provenance type `user` on every content item; Cursor user bubbles), with no harness
   tag list and no wrapper rule. Codex `<send_user_message_question_reply>` items
   labelled `user` are trusted whole (owner decision 7).
2. Check the owner line and the display or agreement line against the indexed `event`
   table: same `source_id`, `line`, `line_sha256`, and `kind` `prompt` or `reply` (columns
   verified, muninn/store_schema.py:104-114). Fork and replay copies cannot back a decision.
3. Tests (changed 25 Nov). Agent-facing CLI and hook output show the stored text.
   They do not show the full owner message (section 5). Add a `<muninn-recall` marker test.
   Add Claude Code shape adjacency tests (scratch test:
   /private/tmp/claude-501/-Users-harrison-Github-muninn/3bd7a8e6-2667-4302-9786-2e2d3177597f/scratchpad/claude_adj_test.py).
4. Document: in-flight learning requests and pre-upgrade staged candidates fail once after
   the upgrade, then work normally. Pre-upgrade decision displays must be shown again.

## Consequences

- Plain-speech and agreement decisions are learned. Lists and conditions stay whole,
  because the proof is the full message. Approvals need no fixed sentence.
- Agents get the model's clean sentence. The real words are on request (section 5).
- Stored knowledge keeps its authority (verified, knowledge_read.py:239-244).
- Accepted risks (owner, 2026-11-15):
  - The agent can read an unclear reply ("ok wait") as approval (both paths).
  - Text the owner pastes into their own message counts as owner text (as Hermes 77a30e91).
  - A Cursor `stop` hook `followup_message` looks like owner text.
  - The model can misjudge adversarial text. Its text can differ from the proof. Agent
    paths show it without the proof (changed 25 Nov, section 5).
  - Mitigation: show the proof; `muninn know retract`.
- (changed 25 Nov) Agents get no proofs, so no byte limit for a proof applies (section 5).

## Test impact

- `a1816d4e^1:tests/fixtures/learning/cases.json` (removed): 0 flip (verified, script; its 51 `untrusted` are non-owner).
- tests/test_review_authority.py: 2 of 4 tests, 61 subtests flip (verified by reading :49-108).
- tests/test_review_authority_commit.py:74-127: full-field cases (passage `None`) flip to
  saved; partial-span cases stay rejected (inferred).
- Decision tests (inferred): test_decision_proof.py:42-70 and :314-329 flip; :156-178
  depends on the full-field rule; decision_support.py:103-107 changes.
- (changed 16 Nov) Branch tests for verbatim binding and `corrected` are removed (inferred).
- New: provenance per provider; markers; a `<name>` wrapper is trusted by label; event-table
  check rejects fork copies; partial span gives no owner support; agreement (3617 line 10125
  after 10118) and question + "yes" save; gap or tool call rejects; one adjacency read per
  pair; long proof gives the pointer line; decision "yes" saves; a display of another
  proposal refuses.

## Owner decisions

1. (2026-11-16) The proof is the full cited message, copied by Muninn; model text unchecked.
2. Re-approval at install: accepted.
3. "yes" to an assistant question: accepted; no "?" rule.
4. `allow_global` stays `false`; all learning stays project scope for now.
5. Cursor: trust.
6. The model text appears only in owner views; agent paths print only the proof.
   Section 5 replaced this rule on 2026-11-25.
7. (2026-11-16) Codex `<send_user_message_question_reply>` items labelled `user` are
   trusted whole, assistant question text included (option A). No code change.

## Open question for the owner

1. Agent-path cap: a proof over 2,000 bytes becomes a "run `muninn know show`" line.
   Accept 2,000 bytes, another number, or no cap?

Owner answer (2026-11-16): accept the 2,000-byte cap for agent paths (hook recall, know context, know search, model input). Over the cap the agent gets the memory id and "proof too long: run muninn know show K_x". Owner views show the full proof.

## Implementation notes (2026-11-16)

- Authority: a partial-span selection gets `untrusted`, so it gives no owner support.
  Trust comes only from the provider's label (Claude `origin.kind` `human`; Codex
  provenance type `user` on every content item; Cursor user bubbles), with no wording or
  wrapper rule: a whole message in one tag, such as `<note>yes</note>`, is trusted like
  any other labelled message. Codex `<send_user_message_question_reply>` items labelled
  `user` are trusted whole (owner decision 7). An owner line needs an indexed `prompt`
  event (`build_record`).
- Support (`review_binding.owner_supported`): a claim needs a cited full `direct_owner`
  message; each cited assistant reply must be a full field paired with a cited owner
  message, or the claim is refused. When a verified ADR 0018 decision is applied, the
  approval reply that enrichment adds proves each claim it backs; the owner approved the
  complete display, so other cited replies need no pairing.
- Adjacency (`review_binding.adjacent_gap`) also needs an indexed `reply` event for the
  assistant line; the commit caches one result per (assistant, owner) pair.
- Agent paths (`knowledge_proof.proof_view`: recall, `know context`, `know search`,
  `muninn search` previews, review reads) replace the claim text with the proof only for
  owner-supported knowledge: preferences, decisions and global knowledge (team lead Q1,
  option A). Facts and procedures keep the model text, as before. The proof marks each
  message `[owner]` or `[assistant]`. A missing proof fails closed:
  "proof unavailable: run muninn know show --proof K_x". Over the 2,000-byte cap, or
  where a preview or recall line has less room, a proof is never cut; the agent gets
  "proof too long: run muninn know show --proof K_x", which prints only the proof.
- Knowledge saved through an ADR 0018 approval gives agents the model text the owner
  approved (owner decision Q2, 2026-11-16), found through the knowledge version's
  application request.
- Owner views: `know list` adds `proofs` (by knowledge ID), `know show` adds `proof`,
  and the decision display text and `know decision status` add `proof`.
- A Codex message with scalar `content` has no indexed event, so it cannot be a display.
- The separate check that every `D_` ID in a display is the intent's `candidate_id` or
  `replacement_id` was removed with owner approval on 2026-11-16: the display must equal
  the target's `show_candidate` text, read as the whole and only field directly before
  the owner reply, so a display of another proposal already fails.
- Upgrade: in-flight learning requests and candidates staged before the upgrade fail
  once (stored evidence authority changes), then work normally. Pre-upgrade decision
  displays must be shown again (the display text changed).

- Session start (owner request, 2026-11-16): the memories are one numbered list between
  two `▓` bars (20 to 72 characters wide), text wrapped at 70, a `When:` line for
  conditions, and one `▓ n: K_x` code line for each memory; no kind, revision, scope,
  evidence IDs or expiry. The frame, usage, search and open lines stay.
- Order (owner decision, 2026-11-16): decisions and preferences, then constraints and
  procedures, then facts and other kinds (lessons), then guide titles; newest first inside
  each group, the same for global memories. Agents read page 1, so the owner's decisions
  come first.
- Pages: every eligible memory in that order is split into consecutive pages that fit
  the provider's start-block limit (Claude and Cursor 4,000 bytes, Codex 2,800). Page 1
  is the start block; `muninn know context --page N [--provider P]` prints page N as
  text. A page shows a memory larger than itself alone, as "memory too long: run muninn
  know show K_x". The footer "▓ k more memories. Before you write code, run: muninn
  know context --page N+1" replaces the
  old omission line; Codex adds `--provider codex`. Page 1 now stops at the first memory
  that does not fit, where the old block skipped it and tried later ones.

## D26: commands of a Codex learning run (2026-11-29)

A Codex learning run reads with shell commands, and no hook can stop one before it runs.
D26 accepts this risk.

Muninn refuses the whole answer when one command is not a Muninn read command.
It uses the same check as the Claude hook, after it removes one known shell.
Codex also starts with web search and network access off.

Remaining risk: the check runs after the run.
A refused command has then already run, and its output has reached the model provider.

Not verified: the check covers command runs only.
Reads of tools such as `view_image` and `multi_agent` can escape it. No test proves this.
