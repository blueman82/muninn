# 0035: Optional local monitoring with Prometheus and Grafana

## Status

Accepted 2026-12-06. It changes ADR 0001, ADR 0002 and ADR 0004.

The merge of this ADR is the approval of the design. Code comes in subsequent changes.

## Context

Muninn is one store for all projects. A monitor of Muninn covers the full installation, not one project.

Muninn writes these signals today. All of them are content-free by ADR 0004.

- `status.json` in the data dir holds the poller heartbeat, such as `passes`, `failed`, `pid` and `alive_at`.
- `calls.jsonl` and `calls.jsonl.1` hold one line for each CLI call, with `cmd`, `ms`, `exit` and `error`.
- `poller.log` and `poller.log.1` hold the events `pass`, `start`, `stop` and `crash`.
- `install.log` in `~/.local/lib/muninn/` holds the install steps as codes.
- `muninn stats` gives counts. `muninn doctor` gives about 40 checks.

The measurements below come from one store of 7.3 GB on 2026-12-05. A user measures their own store again before trusting them.

- A reader can make the poller slow. All 19 failed poller passes overlap a reader call, and each took more than 11 s.
- A manual `stats` run and a manual `doctor` run overlapped two of those failed passes.
- The `search` p95 of 5.3 s is the reader busy timeout of 5000 ms. It is a wait for a lock, not slow work.
- Read errors fall only in installs and in poller passes of more than 10 s. The log had 96 `store_unavailable` errors.
- A crash loop happened before. `poller.log.1` has a `crash` event about each 11 s on 2026-11-09.
- Most `flags.marker` texts are probably the output of Muninn itself. Nobody measured the share.

The values of `actor`, `query_sha12`, `K_` ids, event ids and scope names have no limit. They also connect the work of one person across time. A 12-character hash of a short query is easy to guess.

## Decision

### Install and the on or off value

- D1. Monitoring is optional and off by default. The installer prompt follows the recall-mode prompt in `install/steps_config.py`.
- D2. The flag is `--monitoring on` or `--monitoring off`. With the flag, the installer shows no monitoring prompt.
- D3. With no flag and a TTY, the installer shows the monitoring prompt.
- D4. With no flag and no TTY, the installer keeps the current value. A first install has monitoring off. This follows `choose_recall_mode`.
- D5. The on or off value is the marker file `monitoring.on` in the data dir, with mode 0600. This follows the file `recall.off`.
- D6. No marker file means off. A first install writes no marker file.
- D7. `monitoring.on` joins `DATA_FILES` in `muninn/obs_status.py`, so `doctor` `unexpected_files` accepts it.
- D8. With monitoring off, an install adds no file, no launchd service and no listener. It shows no `brew` question.

### The exporter

- D9. The exporter ships in the pinned release. The command is `muninn metrics serve`. The code goes in `muninn/obs_metrics*.py` and uses only the stdlib.
- D10. The exporter runs in its own launchd service, `com.muninn.metrics`. The template is `launchd/com.muninn.metrics.plist` with the literal `@HOME@`.
- D11. The exporter listens on 127.0.0.1 only. It refuses all other addresses. It answers `GET /metrics` and nothing else.
- D12. The default exporter address is `127.0.0.1:9479`. Prometheus uses `9090` and Grafana uses `3000`, so `9479` is different.
- D13. `muninn metrics serve` has a `--port` flag. With no flag, it uses `9479`. The flag is for runs by hand and for tests.
- D14. The launchd service gives no `--port`. The Prometheus scrape config of the installer targets `127.0.0.1:9479`.
- D15. The exporter takes no `writer.lock`. It does not run `doctor`.
- D16. The exporter reads only these sources: `status.json`, the call logs, the poller logs and `install.log`. It also reads `os.stat` of the store and `os.statvfs` of the data dir.
- D17. The exporter starts at the end of each log. It keeps no record file, because `doctor` `unexpected_files` would fail. Counters reset on a restart, and Prometheus handles resets.
- D18. The exporter runs `muninn stats` at most one time each day, with `MUNINN_NO_CALLLOG=1`. It exports the run time as a gauge.
- D19. The exporter skips the `stats` run during a poller pass and during an install. It also skips it when the poller is stale.
- D20. The exporter counts the lookups with no result from the `stages` flags in `calls.jsonl`. It does not use `stats` for them.
- D21. The exporter keeps its values in memory. A scrape answers from memory and does not start a `stats` run.

### Metric names and labels

- D22. The fixed labels are `cmd`, `exit`, `error`, `provider`, `state`, `event`, `rule` and `le`.
- D23. Metric names and labels change only through a fixed list in code. A test fails when the output holds free text or a name that the list does not have.
- D24. The starter metrics are these:
  - `muninn_calls_total{cmd,exit,error}` and the histogram `muninn_call_duration_seconds{cmd}`.
  - `muninn_poller_index_age_seconds`, the histogram `muninn_poller_pass_duration_seconds` and `muninn_poller_pass_failed_total`.
  - `muninn_poller_crash_total`, `muninn_poller_restart_total` and `muninn_poller_pid`.
  - `muninn_install_active`, `muninn_install_last_timestamp_seconds` and `muninn_reread_pending`.
  - `muninn_store_bytes` and `muninn_disk_free_bytes`.
  - `muninn_stats_run_seconds`, and gauges from the daily `stats` run.
  - `muninn_retrieval_lookups_total` with the counts of the `miss_*` flags.
  - `muninn_alert_active{rule}` and `muninn_exporter_up`.
- D25. The gauges from `stats` are these: events by type, `distinct_texts` and `raw_lines`. Also knowledge by `state`, tombstones by level and `hash_mismatches`. Also start ratings by `provider` and `state`, `ai_commands` sessions with and without lookups, and review requests by `state`.
- D26. The histogram `muninn_call_duration_seconds` has the edges 0.005, 0.025, 0.1, 0.25, 1, 2.5, 4.9, 5.5, 10, 30 and 120 seconds. The edges 4.9 and 5.5 put lock waits in their own band.

### Alert rules

- D27. The exporter evaluates the rules with windows in memory. A rule with "no install" is off during an install and for a short time after it.

| Rule | Limit |
|---|---|
| `poller_stale` | `index_age_s` above 180 for 5 min, no install |
| `poller_crash` | One or more `crash` events in 15 min |
| `reads_failing` | `store_unavailable` increases, no install, `reread.pending` is 0 |
| `pass_failed` | `failed` above 0, no install, `reread.pending` is 0 |
| `poller_restart` | A new pid, no install |
| `hash_mismatch` | `hash_mismatches` above 0 |
| `hook_slow` | `hook prompt` p95 above 200 ms, or `session-start` p95 above 1 s, for 15 min |
| `reads_waiting` | More than 1% of lookups at 4.9 s or more, no install |
| `search_slow` | `search` p95 above 4 s for 30 min, no install |
| `exporter_down` | No scrape for 5 min |

- D28. The dashboard shows these items with no alert:
  - Disk headroom below 30 days, with `predict_linear` on `muninn_store_bytes` against free disk.
  - Adoption, rating coverage, marker texts and review counters.
  - The always-red `doctor` warnings: `db_size`, `review_abandoned`, `review_config`, `review_coverage_gaps` and `review_capture_gaps`.
- D29. The limits of `hook_slow` and `search_slow` get a review after 2 weeks of data.

### How an alert reaches the user

- D30. The exporter writes `alerts.json` in the data dir with mode 0600. It uses the private-file helpers in `muninn/platform_io.py`.
- D31. `alerts.json` holds the active rule codes and the write time `at`. It holds nothing else.
- D32. `alerts.json` joins `DATA_FILES`, so `doctor` `unexpected_files` accepts it.
- D33. SessionStart and UserPromptSubmit show the active rule codes in the human-only `systemMessage`. An example is `muninn alerts: poller_stale, reads_failing`. The line holds no memory text and no ids.
- D34. This ADR accepts Gate 2. The line shows rule codes, not only counts.
- D35. `CLAUDE.md` says that the `systemMessage` line of SessionStart holds only counts. The code change that adds the codes also changes that sentence. This ADR does not change `CLAUDE.md`.
- D36. The prompt hook keeps the `MUNINN_HOOK_DISABLE` check first. Then it reads `alerts.json`. Then it does the recall-off check. Recall off must not hide an alert.
- D37. With no active alert, the output of the prompt hook stays byte for byte as it is today.
- D38. With monitoring on and an `alerts.json` older than 5 min, the hooks show `monitor_stale`.
- D39. The hooks show no alert line when no `monitoring.on` is there, also when an `alerts.json` is there.
- D40. The hooks show the line on each prompt while an alert is active. They keep no record of what they showed.
- D41. The hooks print compact JSON and exit 0 at all times. With a missing or broken `alerts.json`, they show no alert line.
- D42. A new `doctor` check `monitor_alerts` reports the same codes.
- D43. Claude Code and Codex get the line at the next prompt and at session start.
- D44. Cursor gets no line and no new hook. Its prompt hook can show text only when it blocks the prompt. Cursor users see alerts in `doctor` and in Grafana.
- D45. A user who sends no prompt and starts no session sees no line. Muninn is a tool of one user, so this limit is satisfactory.

### Retention and the stack

- D46. Prometheus scrapes the exporter each 60 s, the interval of the poller.
- D47. Prometheus keeps 365 days with a 5 GB cap. The flags are `--storage.tsdb.retention.time=365d` and `--storage.tsdb.retention.size=5GB`.
- D48. Prometheus and Grafana listen on 127.0.0.1 only. Nothing leaves the machine.
- D49. Grafana gets its data source and dashboard from provisioning files of the repo. Grafana does not read `muninn.sqlite`, because it holds read locks and shows content.
- D50. The dashboard rows are health, latency, storage, retrieval, value and safety. Each chart shows each install as a band, from `muninn_install_active`.
- D51. Docker is not necessary.

### Gate 3, the brew question

- D52. The installer shows the question only when monitoring is on, and only when `prometheus` or `grafana` is not on PATH.
- D53. When D52 permits the question, the installer prints the command `brew install prometheus grafana`. Then it shows `Install Prometheus and Grafana now with Homebrew? [y/N]`.

The default is no.

- D54. The installer runs `brew` only after an explicit yes, and only when stdin is a TTY.
- D55. A run with no TTY does not run `brew`. It only prints the command, and only when a tool is not on PATH.
- D56. When `brew` is not on PATH, the installer prints the command and a short note. Then it goes on.
- D57. When `brew` exits with an error, the installer prints the exit code and a short note. Then it goes on.
- D58. A `brew` error does not stop the Muninn install and starts no rollback. The user can run the printed command after the install.
- D59. A usual install writes the config and provisioning files after a yes and after a no.
- D60. `--check` and `--dry-run` write no config file, no provisioning file and no plist.
- D61. `--check` and `--dry-run` run no `brew`. They only print what an install would do.
- D62. D60 and D61 follow ADR 0008.
- D63. The installer tests use a fake `brew`. They do not start the Homebrew `brew`.

### Where the config files go

- D64. The installer writes its monitoring files only into `~/.local/share/muninn-monitoring/`, with mode 0700.
- D65. This folder is not in the data dir, so `doctor` `unexpected_files` does not see it.
- D66. The folder is not in `~/.local/lib/muninn`. There, `prune` and `sweep` erase each folder other than the current release.
- D67. The installer writes these files in that folder:
  - `~/.local/share/muninn-monitoring/prometheus.yml`
  - `~/.local/share/muninn-monitoring/prometheus.args`
  - `~/.local/share/muninn-monitoring/grafana.ini`
  - `~/.local/share/muninn-monitoring/provisioning/datasources/muninn.yaml`
  - `~/.local/share/muninn-monitoring/provisioning/dashboards/muninn.yaml`
  - `~/.local/share/muninn-monitoring/dashboards/muninn.json`
- D68. The installer does not read or write a file below `$(brew --prefix)/etc`. Examples are the Homebrew `prometheus.args` and `grafana.ini`.
- D69. The installer prints the steps that point the Homebrew services at the Muninn files. The user does these steps by hand.
- D70. The installer writes a config file only when no such file is there. It keeps an existing file and prints a note with its path.
- D71. Muninn owns the dashboard JSON, so each install replaces it.
- D72. The Grafana admin password comes from `secrets.token_urlsafe(24)` on the first write.
- D73. The installer stores the password in `grafana-admin-password` in that folder, with mode 0600. An install keeps an existing password file.
- D74. `grafana.ini` holds no password. It reads the file with `admin_password = $__file{PATH}`, a feature of Grafana.
- D75. The password goes to no output, no log, no `install.log` and no repo file. The installer prints only the path of the file.
- D76. Install, upgrade, rollback and `sweep` do not erase or move this folder. Only uninstall erases it.

### Turning monitoring off, uninstall and rollback

- D77. An install that turns monitoring off erases `alerts.json` and `monitoring.on`.
- D78. It also stops the `com.muninn.metrics` service. It erases `com.muninn.metrics.plist` from `~/Library/LaunchAgents`.
- D79. Turning off keeps the Prometheus and Grafana config files and the Homebrew packages. The user can use them for other work.
- D80. An upgrade stops and starts the metrics service again, as it does for the poller.
- D81. Uninstall stops the metrics service and erases the plist, `alerts.json` and `monitoring.on`.
- D82. Uninstall erases `~/.local/share/muninn-monitoring/` as its own step, with and without `--purge`. It prints a note that the user undoes the Homebrew steps by hand.
- D83. Rollback restores `monitoring.on`, `alerts.json`, the metrics service and the plist to their condition before the run. So it removes them when the failed run added them. This follows how rollback restores the recall files.
- D84. A `doctor` check of the metrics service runs only when monitoring is on.

### Gate 4, the status line

- D85. A second alert method is the Claude Code status line. Its status is `Deferred, not decided.` It is a user setting, not a part of the release. No work in this design depends on it.

### The ports of Prometheus and Grafana

- D86. The `ports` 9090 and 3000 are defaults. The user can change them in the files, and the installer keeps the change.

## Consequences

- ADR 0001 changes. With monitoring on, the release holds a second launchd service, `com.muninn.metrics`. It stays one pinned release.
- ADR 0002 changes. The installer gets the monitoring prompt and the `--monitoring` flag in the two modes, `--fresh` and `--upgrade`.
- ADR 0004 changes. Metric names, label names and label values come from fixed lists in code.
- Below ADR 0004, no label holds free text. No label holds an `actor`, a `query_sha12`, a `K_` id, an event id or a scope name.
- Below ADR 0004, `alerts.json` holds rule codes and a time only.
- The files of ADR 0001, ADR 0002, ADR 0004 and ADR 0008 stay as they are. This ADR records the changes, as ADR 0030 did for ADR 0028.
- A scrape adds no line to `calls.jsonl` and makes no reader call. So the monitor does not add lock waits to the poller.
- A user with monitoring off gets the same install and the same hook output as before.
- A Cursor user gets no alert line from a hook.

### Conditions of done for the code changes

A person does the checks marked "(by a person)". The tests do the others.

- `lsof -iTCP -sTCP:LISTEN -n -P` shows only 127.0.0.1 for `9090`, `3000` and `9479` (by a person).
- 1,000 requests to `/metrics` add 0 lines to `calls.jsonl` and make 0 reader calls.
- A test shows that the exporter skips `stats` while the poller runs or an install runs.
- A test shows that `muninn metrics serve` refuses a non-loopback address.
- A test shows that `muninn metrics serve --port` changes the address.
- A test fails when the exporter output holds free text, or a name that the fixed lists do not have.
- Stop the poller and keep a session open. The next prompt shows `poller_stale` about 6 min after the stop. A new session start shows it too.
- With no prompt and no new session, no line shows.
- Run an install. No alert shows.
- Stop the exporter. In 5 min after the last write, the next prompt shows `monitor_stale`.
- With recall off, an active alert shows at the next prompt too.
- With no alert, the prompt hook output is byte for byte the same as before this change.
- With monitoring off, no `alerts.json` is there and the two hooks behave as before.
- With monitoring off, an install adds no file, no launchd service, no listener and no `brew` question.
- `--check` and `--dry-run` write no file and run no `brew`.
- After an install turns monitoring off, `alerts.json`, `monitoring.on`, the metrics service and its plist are not there.
- After uninstall, no `alerts.json`, no `monitoring.on`, no metrics service and no metrics plist are there.
- After uninstall, the folder `~/.local/share/muninn-monitoring/` is not there.
- An install with an existing config file keeps the file byte for byte.
- After a second install, the password file and each kept config file stay there, byte for byte.
- No Homebrew file changes during an install.
- The password is not in the install output or in `install.log`.
- Claude Code terminal: a `UserPromptSubmit` hook prints `{"systemMessage":"muninn alerts: test"}`. The user sees the line and the model does not (by a person).
- The same check in the VS Code extension (by a person).
- The same check in the desktop app (by a person).
- In Claude Code, `{}` changes nothing (by a person).
- Codex TUI: the same output shows the line, and the model does not get it (by a person).
- Cursor gets no alert line and no new hook. `muninn doctor` shows `monitor_alerts`.
- `python3.13 -m tools.check --full` passes.

### Open items

Nobody checked these points.

- The default listen addresses of Prometheus and Grafana. The `lsof` check tests them.
- Claude Code shows `systemMessage` on `UserPromptSubmit` only to the user. This is for the terminal, VS Code and the desktop app. The docs say it for all events, but not for this event alone.
- The Codex result comes from source and unit tests, not from a live run.
- The Cursor result comes from documentation and staff forum posts. No one ran a test.
- Cursor can show `user_message` with `continue: true`. Nobody knows if it does.
- The share of `flags.marker` texts that are the output of Muninn.
- The size estimate of 240 MB a year, and the limits of `hook_slow` and `search_slow`.
- `install.log` has 16 install runs and `poller.log` has 13 `start` events since 2026-12-01. The cause is not known.
- The poller stopped for a short time on 2026-12-05 near 00:05. An install ran from 00:05 to 00:08, but no log gives the cause.
