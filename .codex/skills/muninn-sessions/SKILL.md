---
name: muninn-sessions
description: List and browse past sessions with `muninn sessions` and `muninn session ROOT`. Use when the user asks what sessions exist, what happened last week/yesterday, to see one session in order, or when you need a session id to scope a search.
---

# muninn sessions / session

Browse sessions by date when source text is unknown.

    muninn sessions --since 2026-09-30 --limit 20      # newest first, this repo
    muninn sessions --limit 100                        # at most 100 for each response
    muninn session ROOT                                # one session, in sequence

- `ROOT` is the `session` value from `sessions[]`.
- `sessions` flags: `--all-projects`, `--since`, `--limit`. Each row has provider, event and thread counts, first/last time and a `preview`.
- `--limit N` lists up to N sessions, with a cap of 100 for each response. `has_more` is true when more sessions are in the store than the list shows. The list has no continuation cursor.
- `session` flags: `--from N` to continue with `next_from` from the previous page. Events carry `ref`, `kind`, `role`, `ts`, `preview`, `answer_citable`.
- Previews are navigation only: take a `ref` and run `muninn open REF` before citing.
- Add `--session ID` to a lookup command to limit it to one session.
