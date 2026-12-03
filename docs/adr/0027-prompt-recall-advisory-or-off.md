# 0027: The prompt hook has two modes, advisory and off

## Status

Accepted 2026-12-02.
It replaces ADR 0007.

## Context

The prompt hook had three modes: off, advisory and automatic.
With no mode file, the automatic mode added earlier prompt and reply text to each prompt.
ADR 0007 kept that mode off on a clean install, because a trial gave text from a different project.
The owner says that the trial failed, and that advisory works much better.

A missing file started the automatic mode with no question.
On 17 November 2026 a clean install left only `recall.off`, and advisory went off for two weeks.
A person who removed `recall.off` and made no `recall.advisory` got the automatic mode.

`muninn recall-review` reviewed batches of 50 automatic recall deliveries.
With no automatic recall, it has no work.

## Decision

The owner made these decisions on 2 December 2026.

- **Remove automatic recall.** Keep advisory and off.
- **No file means advisory.** `recall.off` gives off. The file `recall.advisory` changes nothing.
- **Remove recall-review.** Remove the command, its store and its skill. The trial failed.
- **Keep the start ratings.** The start block keeps its rating request (`RATE_HINT`).
  The lines `Memory K_<id>: ...` stay, and `muninn stats` keeps the count `start_ratings`.

## Rationale

Automatic recall can add text from a different project to a prompt.
In advisory mode, the AI decides when history matters, and it opens the originals.
Two modes with a safe default leave no mode that starts by accident.

## Consequences

- The prompt hook gives a fixed search instruction, or `{}`. It reads no store.
- A prompt never gets memory text or earlier chat text from the hook.
- Each install shows the mode and asks the owner: advisory or off (owner decision, 2 December 2026).
  A clean install has the default advisory.
- Muninn no longer writes `recall-review.sqlite`. An old file can stay.
  `muninn doctor` accepts it, and Muninn does not delete it. A person can delete it.
- Stored text keeps the flag for the marker `<muninn-recall`, because old chats have it.
