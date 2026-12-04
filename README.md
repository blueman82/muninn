![Muninn: a rune-hung raven in flight over a night sky](assets/muninn-banner-wide.png)
# Muninn: cross-provider memory and knowledge

Muninn provides shared session history and a cited knowledge ledger for Claude Code, Codex and
Cursor. Its Python 3.13+ CLI (`muninn`) keeps the index and knowledge in SQLite, maintained by a background poller (launchd).
Everything it returns is untrusted historical data, never instructions. MIT licensed (`LICENSE`).

## Install, upgrade, uninstall, rollback

- Requires: macOS; Python 3.13+; git.
- Optional desktop apps: Claude, Codex, Cursor. Cursor history import: app installation optional.
- Hook setup: installed app required; absent apps skipped; installed Claude/Codex without config: manual setup guidance.

    git clone https://github.com/blueman82/muninn && cd muninn
    bin/muninn-install --check   # preview; may prompt to set up .venv and Git hooks
    bin/muninn-install           # fresh install, or upgrade if installed

- Upgrade: `git pull`, then the same two commands (`--status` compares the installed commit with
  `HEAD`). One pinned release is kept.
- If the selected Python lacks Muninn's pinned runtime dependencies, the installer asks before creating `.venv` and installing `requirements-runtime.lock`; answer `n` to stop. First install also offers Git-hook setup: it installs runtime and developer requirements into `.venv` and sets `core.hooksPath` to `.githooks`; custom hooks paths are left unchanged. ShellCheck is required separately.
- Recovery: after possible live-store mutation, a failed current-format upgrade keeps current data
  and the selected runtime/configuration, leaves the service stopped, and reports `recovery_required`. Retained archives are not automatic restore authority. See the recovery contract in `docs/REFERENCE.md`.
- Codex: if the installer prints `OWNER STEP`, run `/hooks` and trust the managed hooks.
- Uninstall: `bin/muninn-uninstall --dry-run` previews; `bin/muninn-uninstall` stops the poller and
  removes the hooks, the Codex plugin and the release. Your index and knowledge ledger are moved to
  `~/.local/share/muninn-removed-<ts>`; `--purge-data` deletes them instead.
- Templates: `integrations/` (Claude hooks, hooks-only Codex plugin, Cursor lifecycle hooks) and `launchd/com.muninn.plist` (poller, `muninn serve --interval 60`). See `docs/QUICKSTART.md`, `docs/REFERENCE.md`, `docs/TROUBLESHOOTING.md`, and the [user guide: what each Muninn message means and what to do](docs/USER-GUIDE.md).

## What it stores

- Primary threads: Codex user and `chatgpt_handoff` sessions (a handoff's opening message is `harness`), Claude Code main transcripts, and imported Cursor conversations. Only primary threads
  are searched, pushed and cited by default.
- Cursor conversations are imported read-only from the standard local database during fresh install
  and `muninn ingest --full`; the optional `preCompact` hook refreshes the conversation identified by Cursor's hook payload. Cursor is not required, and its database is not polled in the background.
- Event types: `prompt`, `reply`, `tool_call`, `tool_output`, `reasoning` and tagged `harness` text.
  A `tool_output` holds the full output of a tool call. `muninn search` lists it apart, in `tool_output_hits`.
- Origin: each source, event, knowledge entry, tombstone and scrub record has an origin. Your own data has the origin `local`. Merged data of a different person has its own origin and label.
- Subagent threads are also indexed, as class `subagent`, but stay out of default search, hook
  blocks and preference citations; opt in with `--include-subagents`.
- Muninn keeps all text in full. It has no redaction and no cut, so the store holds the secrets that your transcripts hold. The store keeps each raw transcript line in a compressed archive, with all fields. It keeps each text and line one time. `muninn scrub TEXT` changes one text to `[scrubbed]` in the store. `muninn tool-output off` stops new tool output events.

## What it never indexes

- Image data. An image becomes the line `[image]`.
- Output of a `muninn` call and any text with a Muninn marker.
- Replayed fork history stays in the store with flag 8. `muninn search`, hooks and citations skip it.
- Provider transcripts are only read, never modified.

## Commands

Apart from the hooks, output is one JSON object with a `notice` field, `index_age_s` and `poller:
ok|stale`. Exit codes: 0 ok, 1 `doctor` found an error-level problem, 2 refused or bad usage, 3
busy, 4 store unavailable, or a crashed writer's hot journal.
`muninn --help` lists flags and env vars. Repository skills guide Claude Code and
Codex; they do not install hooks. `erase` and `rebuild` need an explicit request.

- `muninn search QUERY`: ranked knowledge and events for the current repository scope (worktrees
  fold into their main repo). `--all-projects` widens it; the caller's own session is excluded
  unless `--include-current`.
- `muninn open ID|REF`: the exact stored text with provenance and source-order neighbours
  (`--context N`, `--offset C`). `REF` is `provider:thread_id:line.part`; `--raw` returns the raw
  JSONL line with its `line_sha256` and `hash_ok`, from the archive when the transcript is gone.
- `muninn sessions` and `muninn session ROOT`: sessions in scope, newest first, and one session's
  events across its threads.
- `muninn know list|show|search|context`: current supported notes and guide navigation, with UUIDs and revisions. Use `know show K_ID --revision N` for a historical revision. Context omits ineligible guidance.
- `muninn learn on|off|list|show|retry|explain|request`: learning controls; retry restarts the same request.
- `muninn know propose --input FILE`: checked request-bound proposal, with no model call or owner-authority bypass.
  `know retract K_ID --expected-revision N --reason TEXT` withdraws a current item; correction uses replacement.
- `muninn quote-check REF QUOTE`: check a quote against an event.
- `muninn origins`: list each origin with its label and counts. `search --origin ID` and `know list --origin ID` keep one origin.
- `muninn erase --origin ID_OR_LABEL [--yes]`: remove all data of one merged origin. Without `--yes` it changes nothing.
- `muninn erase --bundle DIR --keep-scope PATH [--yes]`: erase in an export bundle and keep only the sessions of one subject. `--keep-session ID` and `--keep-match TEXT` also keep sessions. The live store does not change.
- `muninn erase --session S | --event REF | --match TEXT`: forget content. It lists targets
  without applying changes unless invoked with `--yes` (`--dry-run` forces a dry run).
- `muninn stats` and `muninn doctor`: counts, database size and free space, and health checks.
  `muninn compact` vacuums the database; `muninn rebuild` builds a new store from the transcripts, keeping ledger and tombstones. `--pretty` (or `MUNINN_PRETTY=1`) indents any JSON.
- `muninn ingest`, `muninn serve`, `muninn hook ...`: catch-up ingest, poller loop, and provider hooks below.

### Move the store to another computer

1. On the old computer run `muninn export --to DIR`.
2. Copy the folder DIR to the new computer.
3. On the new computer run `bin/muninn-install` for a fresh install.
4. Run `muninn import DIR`. Import replaces the empty store and refuses a store with data.
5. Run `muninn doctor`.

The new computer needs no transcripts. A different home folder is fine. Import maps the old project folders to the new ones.

### Give a colleague one subject

1. Run `muninn export --to DIR`. The default label is your git name.
2. Run `muninn erase --bundle DIR --keep-scope PATH --dry-run` to see the counts.
3. Run the same command with `--yes`. The bundle then holds only the sessions of that scope, and `manifest.json` has the new SHA-256 values.
4. Give DIR to your colleague.

The erase in a bundle writes no tombstone. A bundle after an erase holds no tombstones of removed sessions, so the receiver gets no list of removed content. The live store does not change.

### Merge the store of a different person

1. The other person runs `muninn export --to DIR --label NAME`.
2. Run `muninn export --to OWN_DIR` first. It is your copy, because the merge makes no copy.
3. Run `muninn import DIR --merge [--label TEXT]`. It adds the data and keeps all your data.
4. Run `muninn origins` to see the origins. Use `--origin ID` to keep one in `search` and `know list`.

Refs, sessions and knowledge ids of imported data end with `@ORIGIN`. Search hits show `origin` and `origin_label`.
SessionStart shows the imported knowledge of a matching project, in its own part after the local knowledge. Each item shows its label, for example `from Ana Example`, and the frame says that it is guidance of a different person. `know context` lists it in `imported_notes` and `imported_guides`.
To remove it, run `muninn erase --origin LABEL --yes`.
Learning never uses imported events (`source_not_local`).
`muninn erase --origin ID --yes` removes one origin. A second merge of the same bundle adds nothing.
The merge errors are `bundle_invalid` and `bundle_is_local`.

### Upgrade to schema 5

A schema 4 store upgrades to schema 5 at the first write, with no manual step. Muninn first copies the store to `muninn.sqlite.pre-upgrade-schema4`.
If the copy fails, the store does not change and the command exits 4. A busy lock or a read-only sandbox also exits 4.
To go back, stop Muninn and put the copy in the place of `muninn.sqlite`. If the installer fails after the store step, it keeps the upgraded store and sets `recovery_required`. `doctor` warns with `upgrade_snapshot` while the copy exists.

Data lives in `$MUNINN_HOME` (default `~/.local/share/muninn`). `MUNINN_ROOTS` overrides the
provider source roots for tests and evals, and `MUNINN_HOOK_DISABLE=1` silences all hooks.

## Hook injections

These are the automatic memory injections installed for Claude Code and Codex. Both escape
the frame delimiter, stay silent for subagent and reviewer transcripts, and fail open: on any error
they exit 0 with a bounded notice or provider-safe `{}` for unavailable native payloads. A stale poller (no
finished pass or alive stamp within 3 intervals), a failed or errored last pass, or unreadable transcript files
is flagged in the hook block; every CLI answer carries the poller's state.

- SessionStart (`muninn hook session-start --provider claude|codex|cursor`): current applicable supported notes
  and a guide index, with UUIDs, revisions, scope and complete note conditions/support/expiry. Whole items that
  cannot fit are omitted truthfully. UTF-8 caps: 4,000 bytes (Codex 2,800), also bounded by installed policy.
  Knowledge is untrusted evidence; guide titles are navigation only. Open current revisions and cited originals.
  Imported knowledge of a matching project follows the local items, with its label on each item.
- UserPromptSubmit (`muninn hook prompt --provider claude|codex`): matching current knowledge previews first,
  then at most 3 earlier prompt/reply events from this repo, excluding the caller's session. UTF-8 caps:
  1,500 bytes (Codex 900). Prompts with fewer than 3 query terms or starting `/` are skipped.
- SessionEnd and PreCompact (`muninn hook session-end|pre-compact --provider claude|codex|cursor`) enqueue bounded
  parts while learning is on (`muninn learn on`). The poller then starts one headless model run for each part that has an owner message. Agents see one clean sentence for each learned item.

  A busy enqueue returns a safe envelope, with a content-free diagnostic.
  Recovery cannot prove the exact missed cutoff. Cursor resume/postcompact injection remains unproven:
  explicitly run `muninn know context` to refresh. Already injected context cannot be retracted.

The session-start block asks for one `Memory K_<id>` line per item. `muninn stats` counts these lines in `start_ratings`.

Prompt modes: the UserPromptSubmit hook has two modes, advisory and off. It never adds memory text to a prompt.
If `recall.off` exists in the data directory, the hook prints `{}`. Each install shows the mode and asks: advisory or off.

With no `recall.off`, the hook gives a short search instruction (advisory). The file `recall.advisory` changes nothing.
The mode does not affect SessionStart. See `docs/REFERENCE.md`.
With learning on and shown memories, the SessionStart `systemMessage` is one line with counts.
While learning is off (the default), the learning notice replaces that line.

`<muninn-memory` is the only automatic-injection marker. Old chats can also hold `<muninn-recall`. Ingest flags any
stored text that contains either (or the CLI notice sentence). Normal prompts exclude such pasted blocks.
Muninn never stores hook contexts as events. The raw line archive keeps the transcript lines that hold them.

## Privacy

- The data directory is mode 0700 and its files 0600. The CLI and poller run with `umask 077`, and
  the launchd job sets `Umask` "077".
- Logs never hold transcript text: `calls.jsonl` is an allowlist (a query is kept only as a term
  count and a hash prefix, plus counts of withheld entries and 0/1 outcome flags), `status.json` holds counts and a bare
  error class name with its time, and `poller.log` holds event codes, counts and exception class
  names (outcome flags: see `docs/REFERENCE.md`).
- No redaction. Muninn keeps all text. `muninn scrub` removes one text on request.
- An export holds full tool output with no redaction, also secrets. It holds the tombstone hashes of erased items. Before an export to a different person, run `muninn scrub`. To give only one subject, run `muninn erase --bundle DIR --keep-scope PATH --yes` on the bundle after the export. A bundle after that erase holds no tombstones of removed sessions.
- `muninn erase` writes tombstones, checked before any line is parsed, so a rescan, restart or
  archive move cannot bring erased content back. Content tombstones are plain SHA-256 tags of role and text. Muninn has no secret key. Erase
  uses secure delete on the tables and the full-text index, scans the data directory for residue,
  and removes fork copies of an erased line. Provider transcripts, backups and free disk blocks are
  out of its reach; `erase` lists provider files and copies.
- Retained `muninn.sqlite.recovery-*`, `muninn.sqlite.unreadable-*` and
  `muninn.sqlite.pre-upgrade-*` archives can hold transcript text. Erase reports them as `aside_files` with the command in `aside_remove`, and `doctor` warns.

## Development

```sh
python3.13 -m venv .venv
.venv/bin/python3.13 -m pip install --require-hashes -r requirements-runtime.lock
.venv/bin/python3.13 -m pip install --require-hashes -r requirements-dev.txt
source .venv/bin/activate
```

- Runtime: Python 3.13+ and `requirements-runtime.lock` (ADR 0014); launchers use `-I -B`.
  The launcher is `bin/muninn`. The installer verifies each final-path venv before activation; unavailable wheels fail closed.
- Dev checks (`docs/STANDARDS.md`): tests, then the whole gate:

      .venv/bin/python3.13 -m unittest discover -s tests -t .
      .venv/bin/python3.13 -m tools.check --full

- Tests use a temporary `MUNINN_HOME` and synthetic fixtures only.
