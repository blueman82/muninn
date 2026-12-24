---
name: muninn-scrub
description: Change one text to [scrubbed] in the muninn store with `muninn scrub`. Use only when the user explicitly asks to remove a secret or other text from muninn memory and keep the events. Do not run it on your own initiative.
allow_implicit_invocation: false
---

# muninn scrub

A preview is the default:

```sh
muninn scrub TEXT
```

Apply the change:

```sh
muninn scrub TEXT --yes
```

TEXT needs four characters or more.
The command changes TEXT, and its JSON-escaped shape, to `[scrubbed]`.
It changes event texts, archived raw lines, knowledge, learning and decision rows.

It also changes the start of TEXT in a cut `last-prompt` line of Claude Code.
The line stays as it is if a message without TEXT in that chat has the same start.
The events stay. Use `muninn erase` to remove events.

Read the answer:

- `texts`, `events`, `raw_lines` and `knowledge_rows` count what holds TEXT.
- `provider_files` lists the transcripts and saved tool output files that hold TEXT. Muninn does not change them.
- `aside_files` lists older store copies that the command cannot change. `aside_remove` is the removal command.
- `residue` is 0 when nothing holds TEXT after the run. If not, it names the positions.

A new read of the same line or file changes the same text again.
Do not write TEXT in a reply, a note or a log.
