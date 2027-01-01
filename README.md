# hermes-cron

[![Hermes Agent: Plugin](https://img.shields.io/badge/Hermes%20Agent-Plugin-purple)](https://github.com/NousResearch/hermes-agent)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue)](LICENSE)
[![Hermes: v0.21.5+](https://img.shields.io/badge/Hermes-v0.21.5%2B-green)](#compatibility)
[![Tests](https://github.com/itpartypattaya/hermes-cron/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/itpartypattaya/hermes-cron/actions/workflows/tests.yml)

![hermes-cron — safe cron jobs for Hermes Agent](docs/banner.png)

A skill that teaches [Hermes Agent](https://github.com/NousResearch/hermes-agent) to run its cron
scheduler like a careful operator: pick the right lifecycle action, keep jobs cheap and quiet, verify
every change and find the broken layer when a reminder does not arrive. It ships with a read-only
doctor script that complements the built-in `hermes cron doctor`.

## Why

Cron failures in an agent look like success. The tool answers `success: true`, the record says
`paused`, `last_status` is `ok` — and the messages keep coming, or never arrive. Typical causes:

- a bare `30m` was meant as "in 30 minutes" but schedules a job **every** 30 minutes;
- the prompt says "send a summary", so the agent sends it and the scheduler delivers it again;
- `deliver: origin` points at the chat where the job was created, not at the person it is for;
- a record with `enabled: true` and a pause marker never fires, yet the list shows it as scheduled;
- a pinned model ignores `hermes model` and skips the fallback chain when its provider is down.

The skill turns each of these into a rule the agent follows, and the doctor makes them visible.

## What you get

| Part | What it does |
| --- | --- |
| [`SKILL.md`](skills/hermes-cron/SKILL.md) | When to use, lifecycle table, cheap modes, procedure, pitfalls, verification |
| [`scripts/cron-doctor.py`](skills/hermes-cron/scripts/cron-doctor.py) | Read-only health check: scheduler, jobs, delivery, incidents |
| [`references/reference.md`](skills/hermes-cron/references/reference.md) | CLI, `cronjob` tool fields, schedules, statuses, markers, `cron:` settings |
| [`references/troubleshooting.md`](skills/hermes-cron/references/troubleshooting.md) | Symptom runbook: missed, late, duplicated, misrouted, silent jobs |

## Wake the model only when needed

![Four ways a cron job avoids a needless LLM run](docs/modes.png)

| Situation | Mode | How it stays silent |
| --- | --- | --- |
| Text is known in advance; alert watchdog | `no_agent: true` + `script` | empty stdout or `{"wakeAgent": false}` |
| Fresh data needed, real work is rare | `script` pre-check | last line `{"wakeAgent": false}` |
| "Tell me when this changes" | `monitor` (script or URL) | unchanged output skips the agent run |
| The model decides, but not always reports | LLM job | reply exactly `[SILENT]` |

## Debug by layers

![Check the scheduler, the job record, the execution, the delivery and other writers in that order](docs/doctor.png)

When a job misbehaves, the skill walks the layers top to bottom instead of rewriting the schedule:
is the scheduler ticking, is the record consistent, was there an attempt, was the result delivered,
and did a sync or deployment overwrite the change.

## Install

Pick one. Option 1 is the usual choice: the skill lands in `~/.hermes/skills/` and the agent picks it
up from its description.

**1. As a regular skill (recommended)**

```bash
hermes skills install itpartypattaya/hermes-cron/skills/hermes-cron
```

**2. As a portable plugin** (Agent Plugins v1 package: `plugin.json` + `skills/`)

```bash
hermes plugins install itpartypattaya/hermes-cron --no-enable
hermes plugins enable hermes-cron
```

Plugin skills are read-only and namespaced: the agent sees this one as `hermes-cron:hermes-cron` in its skill list
and loads it with `skill_view`.

**3. Manually**

```bash
git clone https://github.com/itpartypattaya/hermes-cron.git
cp -r hermes-cron/skills/hermes-cron ~/.hermes/skills/
```

On Windows the Hermes home is `%LOCALAPPDATA%\hermes`:

```powershell
Copy-Item -Recurse hermes-cron\skills\hermes-cron "$env:LOCALAPPDATA\hermes\skills\"
```

## Use it

Ask the agent in plain words; the skill covers the rest.

- "Remind me in 30 minutes to call the bank." → a one-shot `in 30m`, verified, with the exact time.
- "Pause the morning digest until Monday." → `pause`, plus who resumes it on Monday — Hermes has no
  scheduled resume for recurring jobs — and no new duplicate job.
- "Ping me only if the disk is over 90 %." → a script-only watchdog, tested for silence and for alert.
- "Why didn't the 9 am report arrive?" → doctor first, then the layer that broke, then the fix.

## The doctor

```bash
python3 ~/.hermes/skills/hermes-cron/scripts/cron-doctor.py              # all jobs
python3 ~/.hermes/skills/hermes-cron/scripts/cron-doctor.py --job <id>   # one job + recent runs
python3 ~/.hermes/skills/hermes-cron/scripts/cron-doctor.py --json       # for automation
python3 ~/.hermes/skills/hermes-cron/scripts/cron-doctor.py --no-builtin # skip `hermes cron doctor`
python3 ~/.hermes/skills/hermes-cron/scripts/cron-doctor.py --profile work # jobs of a named profile
```

On Windows:

```powershell
py -3 "$env:LOCALAPPDATA\hermes\skills\hermes-cron\scripts\cron-doctor.py"
```

The doctor looks where Hermes does: in `HERMES_HOME`, or without it in `~/.hermes`, on Windows in
`%LOCALAPPDATA%\hermes` (plus `HERMES_DATA_DIR_SUFFIX`, if set). If you have switched with
`hermes profile use <name>`, both go to that profile; `--profile default` checks the root home. The built-in
check is always sent to the same profile, and the first line of the report names it (`home`, `profile` and
`profile_source` in `--json`).

Inside the skill the path is `"${HERMES_SKILL_DIR}/scripts/cron-doctor.py"`, so it works wherever the
skill is installed. The doctor runs the built-in `hermes cron doctor` when the CLI is found (`PATH`,
`~/.local/bin` or `HERMES_BIN`) and adds what it does not check:

- ticker heartbeat and last successful tick, with the PID that wrote the stamp, and the error of a
  failed tick (`ticker_last_error`);
- a one-line count of jobs by state (`summary` in `--json`);
- disabled, paused and half-paused jobs — the built-in check looks at active jobs only;
- duplicate ids, malformed entries, unknown schedule kinds, a schedule without its expression, interval or
  time, `no_agent` without a script, failure streaks;
- a finished one-shot whose run failed or was not delivered: a finding for a day after the run, and with
  `--job` at any time. Hermes keeps it as `completed`, which the built-in check passes over;
- `last_status=delivery_failed` without a recorded reason, which the built-in check does not report;
- the delivery outcome of each job's latest completed run and open failure incidents from
  `executions.db` (ordered by the real instant, not by timestamp text); an open incident of a removed job is
  a note;
- the same error in three or more jobs within 24 hours, reported once (`shared_failures` in `--json`). It is
  called a fault of the scheduler or its host only when the error names them, as a failed dispatch or a full
  disk does; otherwise the doctor says that a common cause is possible. Per-job fields hide it: they reset on
  the next good run, and a failed dispatch may open no incident at all. Run ids, timestamps, measured durations and PIDs are
  masked before grouping; interruptions by a gateway restart are not counted;
- pinned models and thread-less delivery into chats that use threads;
- a cron store this user cannot write, or one with less than 100 MB free: Hermes 0.21.6+ skips due
  jobs it cannot record. The check reads permission bits and free space and creates no file;
- the sticky `last_failure` (0.21.6+) of a job that has recovered since, as a note;
- a pause Hermes 0.22.4+ set itself after a fire it could not verify — resuming it by hand before
  reading `hermes cron runs <id>` may run the job twice;
- agent jobs that a headless `hermes cron tick` skipped because no gateway was ready: two or more are
  one fault (`skipped_fires` in `--json`), and their overdue slots are not reported one by one;
- a delivery still `queued` an hour after its run (0.22.4+ writes the outcome back once the gateway
  drains), as a note;
- a `bot-chat:<profile>` delivery parked until the target profile can take it, as a note instead of "not
  delivered". If the built-in check calls it not delivered, its verdict stays a finding, for it may have found
  something else too, and the doctor says which line is expected;
- a quota hold and a run cancelled on request, as notes. The built-in check calls both "last run failed" and
  exits with 1; that verdict becomes a note only when it counted nothing else. The failure streak and the open
  incident of a hold are notes until it ends, an incident with another error is not;
- a `script` that is a shell command line (`echo hi`), which 0.22.4+ refuses on create and update;
- a re-run Hermes has planned after a run that never reached its model, with its time, as a note next to the
  failure: the failure notice may wait for it;
- a run that was lost: its process ended before the result was recorded, and the job still shows the run before it.

Without the CLI, and always for `--job`, it performs the basic checks itself: failed last run, undelivered
or unverified result, a missing or overdue `next_run_at` (a job's `jitter_seconds` is allowed for), a failed dispatch, a
script outside the scripts directory or missing (with a hint when it is a command line), a working directory
that is missing or is not a directory. A built-in doctor that crashes, does not start or does not answer in two
minutes is a finding, and the basic checks run here instead. So is a run history that exists but cannot be
read. A new install without `jobs.json` has zero jobs, and the other checks go on.

Exit codes: `0` no fault found, `1` findings (`--job` included), `2` no cron directory, an unreadable
`jobs.json` or an active profile that does not exist, `3` invalid arguments (an empty `--job` or `--profile` too) or an unknown job; with `--json`,
errors are JSON too. `0` does not say that a result was delivered: for that read the run's `delivery:` in the
`--job` output.

```text
profile default (default): /home/me/.hermes

== Scheduler ==
  heartbeat: 12 s ago, PID 41873
  successful tick: 12 s ago

== Built-in hermes cron doctor ==
  | ✓ Cron doctor found no issues
  |   Checked 5 active job(s).

== Jobs ==
  7 total · 4 enabled · 1 half-paused · 1 paused · 1 completed
  …

== Findings ==
  🔴 3f2a9c1d7e44 "Weekly report": enabled=true with a pause marker — Hermes will not run it,
     yet `cron list` shows it as scheduled; pause or resume it properly

== Notes ==
  ℹ️ 8b1e6d0a2f93 "Nightly digest": pinned model (model-x · provider-y) — does not follow
     `hermes model` and does not use the global fallback chain
```

## Safety and privacy

- Read-only. The doctor never ticks, runs, edits or removes a job.
- No network access and no API keys. The only subprocess is the local `hermes cron doctor`, started
  as an argument list without a shell. That command is Hermes code and does what every `hermes` command may do:
  repair malformed entries in `jobs.json`, create `executions.db` or `cron/spread_salt` when they are missing,
  and on Windows restore Hermes' own launcher. `--no-builtin` leaves it out.
- It prints the errors Hermes has stored, so what a failed script wrote may be in the report.
- It reads `~/.hermes/cron/jobs.json`, the ticker stamps, `executions.db` (opened read-only) and
  `active_profile`. It changes none of them and does not read the gateway's admission journals or parked deliveries. Like any
  SQLite reader of a WAL database it may create the `-shm`/`-wal` files Hermes itself uses; without
  write access to `cron/` it reads the main file without locks and says so in its notes. A database
  that is locked by a writer is reported as unreadable, not read around.
- Control characters in job names and error texts are printed spelled out (`\x1b`, `\n`), so that they can
  neither drive the terminal nor add lines to the report.
- The skill registers no tools, hooks or middleware and needs no environment variables.

## Compatibility

Hermes Agent 0.21.5 or newer, checked against the source of 1.1.2. The doctor needs Python 3.9+ and is tested on
Linux and Windows.

- `in 30m` is one-shot; `30m` and `every 30m` repeat; `every monday 9am` and `weekdays at 9am` become
  cron expressions;
- jobs follow `cron.model` or the main model at fire time unless pinned;
- since 0.21.6, `enabled_toolsets: []` means a job with no tools, not the default set; such a job goes
  back to the default set only by recreating it (since 0.23.2 the web dashboard keeps a stored `[]`);
- the agent tool is `cronjob_manage` (old name `cronjob`) and is loaded on demand through `tool_search`;
- one gateway serves every profile; a named profile's jobs live in `~/.hermes/profiles/<name>/` —
  `--profile <name>` points the doctor there;
- a job runs only when `enabled` is true and it carries no pause marker;
- the ticker heartbeat is `<epoch> <pid>` (older `<epoch>` stamps are still read);
- since 0.22.4 agent jobs run through the gateway that owns the store: `hermes cron tick` from an external
  scheduler runs only `no_agent` jobs while no gateway is ready, and a fire Hermes cannot verify pauses
  the job until it is reconciled;
- since 0.22.4 `script` must be a file under `scripts/`; a command line is refused;
- since 0.22.6 a manual run is an extra fire (it spends neither a future slot nor a `repeat` count),
  `hermes cron cancel` stops a live run, a job can carry its own `timezone`, `catch_up` and
  `grace_minutes`, and skipped slots are booked as `missed` runs, which the doctor does not count as
  failures;
- since 0.23.2 error text in `jobs.json` and `executions.db` is redacted and cut to 2000 characters, so
  the doctor shows it that way;
- since 1.0.0 a refused delivery opens an incident that only a delivered message closes, and a `bot-chat`
  output is parked also when its target is busy;
- since 1.0.8 `jitter_seconds` starts a cron slot up to an hour late on purpose;
- since 1.1.0 a job the agent creates, changes or resumes may need the person's answer on a card first. The skill
  tells the agent how to read a proposed or declined job and not to go around the card through the CLI;
- since 1.1.0 a job the agent creates without naming toolsets, and that only messages the person, gets read-only tools;
- since 1.1.2 Hermes may itself offer to repeat a task it has just finished (CLI, TUI, Desktop; a test so far). The skill
  tells the agent where such a job comes from and not to suggest a declined one again.

What the core's main branch has beyond 1.1.2 is described too and marked "after 1.1.2": re-runs after a provider outage and
of one-time jobs, a longer history for rare jobs, and a shorter answer of the tool about a failed script.

On an older Hermes, check flags with `hermes cron create --help` before following the examples.

## Scope

The skill covers the standard Hermes cron contract and assumes no repository, user, chat, timezone or
delivery target. GitOps snapshots, three-way merges, persistent configuration and organization-specific
alert routing are out of scope; keep them in a separate local skill loaded alongside this one.

## Repository layout

```text
plugin.json                      # Agent Plugins v1 manifest
skills/hermes-cron/
  SKILL.md
  scripts/cron-doctor.py
  references/reference.md
  references/troubleshooting.md
tests/test_cron_doctor.py        # stdlib unittest, no network
contract/test_core_contract.py   # the doctor on a store real Hermes core wrote
docs/                            # images used by this README
```

## Development

```bash
python3 -m unittest discover -s tests -v
```

The unit tests build `jobs.json` and `executions.db` by hand; CI runs them on Linux and Windows. CI also runs
`contract/` against the latest Hermes release, on every change and once a week: the core itself creates, pauses
and runs no-agent jobs, and the doctor must read that store with no false findings and with every planted fault
found. It also checks the texts by which the doctor knows a state that has no field of its own. Locally it needs Hermes core installed in the same Python:

```bash
python3 -m unittest discover -s contract -v
```

Issues and pull requests are welcome.

## Author

Anton Vaskov — Telegram [@passone](https://t.me/passone), GitHub [itpartypattaya](https://github.com/itpartypattaya).

## License

[MIT](LICENSE)
