# 0038: Copies and leftovers after an erase

## Status

Accepted 2026-12-24. It changes ADR 0028 and ADR 0030 for the raw lines that an erase removes and reports.

## Context

A provider can write one message in two or more transcript lines. Muninn makes an event from only one of them. The raw line archive keeps all of them.

- `erase --event` removed only the line of the event. The full text stayed in a second line, and the answer said `residue: 0`. An export contained that line.
- The leftover check ignored a sample if the archive had it. Thus a session erase could not report `raw_line:N`.
- The leftover check did not find JSON-escaped text.
- The check read the archive again for each of 50 samples. One session erase held `writer.lock` for 679 s on a store of 4.8 GB.
- One file that Muninn could not read stopped a completed erase with an error.

A first draft removed each line with no event that had the erased text. For 1,000 sampled events, those lines also held 759 long texts that no event has. The erase of one message removed 287 more memory versions.

## Decision

### What an event erase removes

- D1. `erase --event` also removes a raw line with no event if all its message text is erased text. This applies to the same thread and its fork family. The erase writes the usual line tombstones.
- D2. A line that also holds other message text stays. Erase changes only the erased text in it to `[scrubbed]`. `scrubbed_lines` counts these lines, also in a dry run.
- D3. `session_meta` and `turn_context` lines stay, because a full read gets the thread class and the folder from them.
- D4. If a different event of the thread has the same text, the copies stay. Nothing in a copy tells which event it belongs to. The erase of the last equal event removes them.
- D5. The start of a prompt in a `last-prompt` line of Claude Code gets the same change. If a different message has the same start, the line stays as it is.
- D6. A dry run counts the lines and the memories that go.

### How the change stays

- D7. Erase writes a scrub record for each changed line. Thus a full read of the transcript changes the same text again. ADR 0030 gave these records only to `muninn scrub`.
- D8. A changed line gets no tombstone, because a line tombstone cancels the memories from that part of the chat.
- D9. An open chat can write an erased message again in a new line with no event. Examples are a `last-prompt` line and a summary. Thus erase also records content tombstones for the `last-prompt` text and for the message without its outer space. `ingest` hashes the message fields of each such line and changes the text that agrees. It writes scrub records for the change, with the hash and the number of the line. If an earlier event of the chat has the same text, the line stays. A chat with no erase does no more work.
- D10. An erase in a bundle writes no scrub records, because a record tells the receiver that text is gone.

### What the answer reports

- D11. `raw_line:N` counts the raw lines that no kept source has and that hold a sample. It also counts each line with no event that holds the text of an erased event of the thread.
- D12. A quotation in the line of a kept event is not a leftover.
- D13. A file that Muninn cannot read is in `residue`. A file that goes away during the check is not. The erase completes with the two types of file.
- D14. The check reads the store one time for all samples.

### Empty space in the store file

- D15. SQLite can keep removed text in empty space of a page, also with `secure_delete`. If the check finds erased text in the store file, the command does one `VACUUM` and looks again. This applies to erase and to `scrub`.
- D16. If the disk is too full or a read is active, the erase stays complete. `residue` names the store file, and `residue_note` gives the reason.
- D17. No user must remember `muninn compact`. Each erase, `scrub`, import, merge and replay of an erase removes the file `erase.clean` first. Only a complete `VACUUM` makes it again. With no such file, the poller does the `VACUUM`. A stop, a full disk or an active read only postpones this. A store of an earlier version gets one `VACUUM`.
- D18. The poller waits until no chat has changed for 10 minutes, but not longer than one day while it runs. If the `VACUUM` cannot run, it tries again after 10 minutes or more. This is not a poller error, so it starts no alert `pass_failed`.
- D19. A check that finds nothing does not make the file. The check looks for 50 texts at most. On a store copy, it did not see one short text in 1 of 6 session erases.
- D20. The poller also does the `VACUUM` for much free space. The limits are more than 25% and more than 64 MiB.

## Rejected

- Do a `VACUUM` in each erase command. It is not necessary in most erases, and the user must wait for it. The poller does it at a quiet time.
- Do a `VACUUM` only after a replay that removed rows. A stop between the commit and the `VACUUM` leaves no row to remove, and the text stays.
- Keep the mixed lines and tell the user to run `muninn scrub TEXT`. One erase must be sufficient. In a sample, 229 of 250 Claude prompts made the second command necessary.
- Remove each line that has the text. The loss of other text and of memories is too large, and it is not reversible.
- Pair equal messages with their copies by position. This is a guess, and it can remove an incorrect line.

## Consequences

- One erase is sufficient for the messages of the sample. After each of 1,000 erases, no erased text stayed in the store, and no text of a different message changed.
- The change of text in a line cancels no memory.
- A new version of Claude Code can cut the prompt at a different position. Then erase does not know a `last-prompt` line that comes after it, and `muninn scrub TEXT` is necessary.
- `ingest --full` and `rebuild` use only the earlier events. Thus they can change a line between the erased message and a subsequent equal message. The kept message stays complete.
- An erase of one event took 8 to 22 s on a store of 4.8 GB. A session erase took 75 s.
- The `VACUUM` takes 0.5 to 5 minutes on a store of 4.8 GB. Almost all reads get no answer in that time. It was necessary after 1 of 10 session erases.
- On a copy of a store of 4.8 GB, the `VACUUM` took 75 s. SQLite gave no control back in the last 24 s. A stop of the poller in that part ends in a kill. SQLite then repairs the store at the next open, and the poller does the `VACUUM` again.
- The check does not look for a text of fewer than 12 bytes. It does not report a text of fewer than 48 characters in a longer value. A longer value that quotes the text can count by mistake.
- Erase does not find the text in a new, longer message. It also does not find it in a chat that Claude Code copied from this chat.
- A fork can have the text after its own first message. Erase keeps it as a new message.
- `muninn erase --match TEXT` removes the text from these three positions.
