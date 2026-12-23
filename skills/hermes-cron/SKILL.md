---
name: hermes-cron
description: Create, change, pause and debug Hermes cron jobs.
version: 1.5.5
author: "Anton Vaskov (itpartypattaya), https://t.me/passone"
license: MIT
compatibility: Hermes Agent >= 0.21.5 (checked against 1.0.8)
allowed-tools: cronjob_manage terminal read_file
tags: [cron, scheduler, reminders, watchdogs, ops]
---

# Hermes Cron Skill

Operating rules for Hermes cron: reminders, recurring digests and watchdogs. It covers choosing the
right lifecycle action, keeping jobs cheap and quiet, verifying every change and diagnosing a job
that did not fire, fired twice or went to the wrong chat. It does not cover the operating system's cron daemon, GitOps
layers or delivery policies of a particular installation — keep those in a separate local skill.

## When to Use

- The user asks for a reminder, a recurring digest, a watchdog or "do X every …".
- The user asks to pause, resume, disable, remove or change an existing job.
- A job did not fire, fired at the wrong time, fired twice, or delivered to the wrong place.
- You are asked what is scheduled, or whether a change actually took effect.

## Prerequisites

- The `cronjob_manage` tool (old name `cronjob`; the toolset is `cronjob`) or the `hermes cron` CLI
  through `terminal`. The tool is loaded on demand: if it is not in your tool list, find it with
  `tool_search` before falling back to the CLI.
- A running gateway: the scheduler ticks inside it once a minute.
- Python 3 for the bundled read-only doctor. No network access, no API keys.

## How to Run

Start every cron task with the read-only doctor through `terminal`:

```bash
python3 "${HERMES_SKILL_DIR}/scripts/cron-doctor.py"               # all jobs
python3 "${HERMES_SKILL_DIR}/scripts/cron-doctor.py" --job <id>    # one job + recent runs
python3 "${HERMES_SKILL_DIR}/scripts/cron-doctor.py" --json        # machine-readable
python3 "${HERMES_SKILL_DIR}/scripts/cron-doctor.py" --no-builtin  # skip the built-in check
python3 "${HERMES_SKILL_DIR}/scripts/cron-doctor.py" --profile <name>  # a named profile's jobs
```

On Windows use `python` (or `py -3`) instead of `python3`. The doctor finds the Hermes home by the same
rule as Hermes: `HERMES_HOME`, else `%LOCALAPPDATA%\hermes` on Windows and `~/.hermes` elsewhere.

It runs the built-in `hermes cron doctor` and adds what that check does not cover: ticker stamps and
the last tick error,
disabled, malformed and half-paused jobs, a schedule without its expression, interval or time, a finished
one-shot whose run failed or did not arrive (for a day; with `--job` always), failure streaks, the delivery
outcome of each job's latest
completed run, open failure incidents, one error across three or more jobs in the last 24 h, pinned
models, a cron store that cannot be written or is almost full, the last failure of a job that has
recovered since, a pause Hermes set itself after an unverified fire, agent jobs a headless tick
skipped for want of a ready gateway (reported once), a delivery still `queued` an hour later, a
bot-chat delivery parked until its target profile can take it and a `script` that is a command line. The
doctor never runs, edits or removes a job; the built-in check it calls loads `jobs.json` through Hermes, which may repair malformed
entries — `--no-builtin` skips it. Either way SQLite may create the `-shm` and `-wal` files next to
`executions.db`, as for any reader of it. Exit codes: `0` no fault found, `1` findings (also for `--job`),
`2` no cron directory or an unreadable `jobs.json`, `3` bad arguments or an unknown job. `0` is not a proof of
delivery: see Verification. A new install without `jobs.json` has zero jobs, which is not a fault.

## Quick Reference

| The user wants | Action | Check afterwards |
| --- | --- | --- |
| "Be quiet until a date" | `pause`; say who resumes it and when | `enabled=false`, `state=paused`, resume plan stated |
| "Create it, but not yet" | create with `paused` + `paused_reason` | created disabled in one write |
| "Remind me in 30 minutes" | schedule `in 30m` | kind `once`, exact time |
| "Every 30 minutes" | `30m` or `every 30m` | kind `interval`, next run |
| "Weekdays at 9" | `0 9 * * 1-5` or `weekdays at 9am` | `next_run_at` in the configured `timezone` |
| "Run it now" | `run` (real run, in the background) | result arrived where expected |
| "Run it when X happens" | webhook route with `cron_job: <id or name>`; keep a rare schedule as a sweep | the route answers `202`, the run is in history |
| "Repeat that one-off reminder" | `hermes cron resume <id> --at <ISO>` (one-shots only) | new `next_run_at` |
| "Delete it" | `remove`, plus any persistent definition | it does not come back after a sync |

How to keep a job from waking the model in vain:

| Situation | Mode | How it stays silent |
| --- | --- | --- |
| Text is known in advance; alert watchdog | `no_agent: true` + `script` — stdout is the message | empty stdout or `{"wakeAgent": false}` |
| Fresh data needed, real work is rare | `script` without `no_agent` — a pre-check feeding the prompt | last line `{"wakeAgent": false}` |
| "Tell me when this changes" | `monitor` — a script or an http(s) URL | unchanged output skips the agent run |
| The model must decide, but not always report | a normal LLM job | reply exactly `[SILENT]` |

Memory between runs: `continuity: true` shows each run its own previous output; `context_from`
injects another job's last output; `hermes cron notepad <id> set <key> <value>` keeps small
cursors (key up to 128 characters, 16 KB per value, 64 KB per job; an oversized write is refused and
saves nothing) that are injected into the prompt. There is no notepad tool: a run writes it through
`terminal`.

## Procedure

1. Run the doctor. A list without `--all` hides disabled jobs (paused ones are shown, marked
   `[paused]`): "not in the list" is not "absent".
2. Look for a duplicate by meaning — schedule, delivery target, script, purpose — not by name.
   "Set a reminder" often means an existing job is paused or broken; update it instead.
3. Pick the lifecycle action and the cheapest mode from the tables above.
4. Write a self-contained `prompt`: a cron session has no chat history and cannot ask questions.
   Ask the model to "write the summary", not to "send" it — the scheduler delivers the final reply.
5. Set `deliver` deliberately. Omitted means the chat where the job was created (`origin`), not the
   person the text is for. Explicit form: `platform:chat_id:thread_id`; also `local`, `all`, or
   several targets separated by commas. Since 0.23.6 the default for an agent job created in a Desktop or
   Web chat (not Bot Chat) is `inbox`: the run waits unread in the app's Inbox, nothing is sent to a
   messenger. Route failure notices with `failure_deliver`.
6. Give only the `enabled_toolsets` the job needs; omit the field for the default set — `[]` means
   no tools at all. Leave the model unpinned unless the user asks.
7. After the change, read the job back and run the doctor with `--job <id>`. For a script job, run
   the script once on its own with safe input; for a watchdog, test both silence and the alert.
   `hermes cron run <id>` exits with `1` when that run ran in place and failed (0.22.4+).
8. Report the observed fact: what changed, when it runs next and where the result will go.

## Pitfalls

- **Tool success is not delivery.** `success` means the record changed. Read it back.
- **A bare duration repeats.** `30m` is an interval; a one-off delay needs `in 30m`.
- **Half-pause.** A job runs only if `enabled=true` and it has no pause marker (`state=paused` or
  `paused_at`). `enabled=true` plus a marker never fires, yet `cron list` shows it as scheduled.
- **Missed slots.** A slot missed while paused fires once after `resume` (or is skipped by
  `cron.catch_up_missed: false`); a gateway restart can also trigger one catch-up run. Since 0.22.6 a
  job's own `catch_up` (`--catch-up on|off`) and `grace_minutes` override the global setting, and
  skipped slots show as a `missed` row in `hermes cron runs <id>`.
- **`cron run` in `hermes console` could resume the job.** Up to 0.23.4 the console's `cron run <id>`
  cleared the pause before it ran; since 0.23.5 it refuses a paused job, like `hermes cron run`, `/cron run`
  and the tool. Resume deliberately, then run.
- **No date-based resume for recurring jobs.** `resume --at` and `--run-now` re-arm one-shots only.
- **Cron sessions cannot schedule.** The `cronjob` toolset is off inside cron runs
  (`cron.allow_agent_scheduling: false`); `messaging` and `clarify` are always off. A cron run that
  "resumed" another job in text did nothing.
- **Pinned models skip fallback.** A job with `model`, `provider` or `base_url` set ignores
  `hermes model` and does not use the global fallback chain; unpinned jobs follow `cron.model`, if set,
  otherwise the main model.
- **An empty toolset list is a zero-tool job.** Since 0.21.6 `enabled_toolsets: []` keeps the agent
  without any tools; it no longer clears the restriction. Omitting the field gives the default set
  only on create; on update it keeps the current list. Neither the tool nor the CLI removes it, and since
  0.23.2 the web dashboard keeps a stored `[]` too (it still clears a non-empty list): recreate the job.
- **Monitor output must be stable.** A timestamp in the output makes every tick look changed. The
  first tick always wakes the agent. `monitor` cannot be combined with `no_agent`. Since 0.23.2 a
  monitor URL on a private or internal address fails unless `security.allow_private_urls: true`.
- **A job that worked can be blocked after an upgrade.** The prompt is scanned again at every fire; a
  `curl` that sends a secret variable is refused for every host, GitHub included. Use
  `gh api` or move the call into a `--script`.
- **Unattended runs stop tool loops.** In cron, 8 failures of one tool end the run
  (`tool_loop_guardrails.non_interactive_hard_stop_enabled`). The same call repeated 5 times is no longer
  executed: since 0.23.6 the model is told to change course and the run goes on, before that the run ended.
  Fix the call the prompt makes; do not raise the limit to get past a broken tool.
- **A run whose every tool call was refused is a failure.** Since 0.23.6 a run in which a plugin, a
  guardrail or the approval policy refused all tool calls is recorded as failed, whatever the reply says.
- **Each profile has its own jobs.** One gateway serves every profile, but jobs, scripts and the
  heartbeat live in `~/.hermes/profiles/<name>/`; look there (`--profile <name>`), not in `~/.hermes`.
- **Not every pause is the user's.** Since 0.22.4 Hermes pauses a job itself when it cannot verify a
  fire (`paused_reason` starts with `Cron execution unverified`, `unknown_execution:`,
  `Canonical cron unknown` or `cron admission identity conflict`) and may lift that pause once the run
  is reconciled. Check `hermes cron runs <id>` for an `unknown` run before resuming by hand: the fire
  may have run already.
- **`hermes cron tick` needs a ready gateway for agent jobs.** Since 0.22.4 a tick from an external
  scheduler runs only `no_agent` jobs while no gateway is ready; the others get `last_fire_error`
  `Skipped: the gateway is …`, no run is recorded and the refused slot is not spent. Start the
  gateway; do not edit the jobs.
- **`script` is a file, not a command.** Since 0.22.4 a `script` with whitespace that names no file
  (`echo hi`) is refused on create and update. Put the command into a file under `scripts/`.
- **Scripts live in the profile's `scripts/`** — `~/.hermes/scripts/`, or
  `~/.hermes/profiles/<name>/scripts/` for a named profile. Paths outside it are blocked; `.sh`/`.bash` run in
  bash, everything else in Python; use `--interpreter` for your own venv.
- **Failures alert once per incident.** Repeats wait `cron.failure_repeat_alert_hours` (6 h);
  `hermes cron incidents ack <id>` silences one. Since 1.0.0 a refused delivery opens an incident too; a good
  run does not close it, only the next delivery that arrives does. `[CRON_FAILURE]` on the first line of a reply
  records the run as failed. A future `quota_hold_until` next to `last_status=error` is a quota hold,
  not a bug.
- **A parked bot-chat delivery is not lost.** When the target profile's gateway is down (since 1.0.0 also
  when it is too busy to take the message), Hermes parks a `bot-chat:<profile>` output and hands it over
  once. Meanwhile the run is `delivery_queued`, with the receipt in `last_delivery_queued`; the reason reads
  `… queued (receipt …): target profile not running; admitted once it clears`. Start the target profile; do
  not resend.
- **One error in many jobs may be one fault.** When the doctor reports the same error across several jobs,
  look for the common cause before editing them one by one: a provider, an API, a credential, a shared
  script. If the doctor says the scheduler or its host is broken (a failed dispatch, a full disk), fix that
  first. `last_status` and `failure_streak` reset on the next good run; read the run history, or
  `last_failure` (0.21.6+), which keeps the time and reason of the last failure.
- **An unwritable store skips jobs.** On a full disk, a read-only mount or wrong permissions, Hermes
  0.21.6+ skips due jobs it cannot record; `hermes cron status` leads with a warning. After the fix
  each skipped job fires once — nothing to resume.
- **Persistent writers win.** If a removed or disabled job comes back, a sync or deployment rewrites
  `jobs.json`; change the source of truth, not only the runtime file.

## Verification

```bash
python3 "${HERMES_SKILL_DIR}/scripts/cron-doctor.py" --job <id>
```

Exit code `0` means only that no fault was found: a job that never ran, or a message still in the queue, is
no fault. To confirm a change, compare the state, schedule, delivery target and next run in the output with
what was asked. To confirm that a result arrived, find that run by its time in the list and read its status
and `delivery:`:

- `completed` with `delivered` — the target accepted the result (with `--json`, a filled
  `job.last_delivery_unverified` means the platform gave no evidence: look in the chat);
- `suppressed` — intended silence or `local`; `queued` — not there yet, check again later;
- `failed` or `not_configured` — it did not arrive. On 1.0.8+ `hermes cron runs <id>` tells a refusal from a
  send that was cut off and may have arrived: do not resend the latter blindly;
- a `failed` run with `delivered` — the failure notice arrived, not the result;
- no such run or no `delivery:` — nothing is confirmed.

Report a delivery as done only in the first case. Field and CLI reference:
`references/reference.md`; symptom runbook: `references/troubleshooting.md`.
