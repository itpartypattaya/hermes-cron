---
name: hermes-cron
description: Create, change, pause and debug Hermes cron jobs.
version: 1.6.1
author: "Anton Vaskov (itpartypattaya), https://t.me/passone"
license: MIT
compatibility: Hermes Agent >= 0.21.5 (checked against 1.1.2)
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
  `tool_search` before falling back to the CLI. The CLI shows no consent card, so never use it to get
  around one (see Consent).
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

On Windows use `python` (or `py -3`) instead of `python3`. The doctor checks the home that a bare `hermes`
command would use: `HERMES_HOME`, else `%LOCALAPPDATA%\hermes` on Windows and `~/.hermes` elsewhere, and from
that root on to the profile chosen with `hermes profile use`. Its first line names the profile and the
directory: make sure that it is the one you mean, and pass `--profile <name>` (`default` for the root) if not.

It runs the built-in `hermes cron doctor` and adds what that check does not cover: ticker stamps and
the last tick error, a run that was lost before its result was recorded, a re-run Hermes has planned itself,
disabled, malformed and half-paused jobs, a schedule without its expression, interval or time, a finished
one-shot whose run failed or did not arrive (for a day; with `--job` always), failure streaks, the delivery
outcome of each job's latest
completed run, open failure incidents, one error across three or more jobs in the last 24 h, pinned
models, a cron store that cannot be written or is almost full, the last failure of a job that has
recovered since, a pause Hermes set itself after an unverified fire, agent jobs a headless tick
skipped for want of a ready gateway (reported once), a delivery still `queued` an hour later, a
bot-chat delivery parked until its target profile can take it and a `script` that is a command line. The
doctor never runs, edits or removes a job. The built-in check it calls is a `hermes` command like any other: it may repair
malformed entries of `jobs.json`, create `executions.db` or `spread_salt` when they are missing and, on Windows, restore
Hermes' own launcher; `--no-builtin` skips it. Either way SQLite may create the `-shm` and `-wal` files next to
`executions.db`, as for any reader of it. Exit codes: `0` no fault found, `1` findings (also for `--job`),
`2` no cron directory, an unreadable `jobs.json` or an active profile that is gone, `3` bad arguments or an unknown job. `0` is not a proof of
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

## Consent (Hermes 1.1.0+)

When you create, change or resume a job with `cronjob_manage`, Hermes may show the person a card first.
What it asks depends on the job as it will be saved, not on what you say about it:

| The job or change | What happens |
| --- | --- |
| The person asked for it this turn; it only messages them, has read-only tools, no script, no pinned model | a review model compares the request with the job; normally saved without a card |
| You suggested it, or the review did not approve it; the same limits | one card for all such jobs, after your reply |
| It posts elsewhere, runs a script (`script`, `no_agent`, a monitor script), or has any other tool, MCP servers included: a named list without `no_mcp` has them | its own card every time |
| `update` of what runs, when, or who sees it; `resume` of a paused job | "Change this job?" card every time |
| `pause`, `run`, `remove`, a new name | no card |

Read the answer before you say anything is scheduled:

- `proposed: true` — **not saved yet**, although `success` is `true`. Say what you suggested, not that it is
  scheduled; the person's choice reaches you with their next message.
- `declined: true` — nothing was saved. Say so in one line and stop: no retry, no `hermes cron create` through
  `terminal`, no edit of `jobs.json`. Offer it again only if the person asks.
- `tell_user` — saved without a card. Pass that line on, with its undo command if it has one.

**The card does not guard the audience.** Hermes counts a home channel as the person's own chat, even when it is a
group: `deliver: telegram`, or `origin` for a job without a chat of its own, may go there without a card. Find out which
chat it is before you create the job, and name it in your answer.

Before you call the tool, tell the person that a card will come and why, for example because the job runs a script.
Yolo and `approvals.mode: off` do not remove the cards. `cron.proactive: false` does not either: it only
stops you from proposing jobs on your own. Where nobody can answer (`hermes chat -q`, the API server, kanban
workers), jobs are saved at once.

**A card that you did not cause.** Since 1.1.2 Hermes itself may ask, under your reply, whether to repeat the task you
have just finished ("you just had this done once"). So far that is a test on some new installs, in the CLI, TUI and
Desktop only. The job exists only if the person allowed it: call `list` before you create one for the same task, and do
not suggest a task again whose offer they turned down. `cron.proactive: false` stops these offers.

## Procedure

1. Run the doctor. A list without `--all` hides disabled jobs (paused ones are shown, marked
   `[paused]`): "not in the list" is not "absent".
2. Look for a duplicate by meaning — schedule, delivery target, script, purpose — not by name.
   "Set a reminder" often means an existing job is paused or broken; update it instead.
3. Pick the lifecycle action and the cheapest mode from the tables above.
4. Write a self-contained `prompt`: a cron session has no chat history and cannot ask questions.
   Ask the model to "write the summary", not to "send" it — the scheduler delivers the final reply.
5. Set `deliver` deliberately. Omitted means the chat where the job was created (`origin`), not the
   person the text is for; from the CLI or TUI, which are no chat, it means `local`: saved, sent to nobody. A bare
   platform name (`telegram`) and `origin` without a chat go to a home channel. Explicit form: `platform:chat_id:thread_id`; also `local`, `all`, or
   several targets separated by commas. Since 0.23.6 the default for an agent job created in a Desktop or
   Web chat (not Bot Chat) is `inbox`: the run waits unread in the app's Inbox, nothing is sent to a
   messenger. Route failure notices with `failure_deliver`.
6. Give the job only the `enabled_toolsets` it needs. On 1.1.0+ omit the field for a job that only messages the
   person and at most looks things up: it gets a read-only set (`web`, `search`, `x_search`, `vision`,
   `session_search`, as far as the cron platform has them; no MCP servers). In every other case name the
   complete list, `terminal`, `file` or `browser` included, and add `no_mcp` unless the job needs MCP servers:
   a list without it also brings every enabled MCP server, unless it names some. `[]` means no tools at all.
   Leave the model unpinned unless the user asks.
7. After the change, read the job back and run the doctor with `--job <id>` (a `proposed` job has no
   id yet). For a script job, run the script once on its own with safe input; for a watchdog, test both silence and the alert.
   `hermes cron run <id>` exits with `1` when that run ran in place and failed (0.22.4+).
8. Report the observed fact: what changed, when it runs next and where the result will go.

## Pitfalls

- **Tool success is not delivery.** `success` means the record changed, or, with `proposed: true`, not even
  that. Read it back.
- **A new job cannot do its work.** The run says it has no terminal, files or browser: since 1.1.0 a job
  that you create without naming toolsets, and that only messages the person, is read-only. The doctor with
  `--job <id>` shows `tools:`. `update` replaces the list, so send all of it: the toolsets the job has, `no_mcp`
  included, plus the missing one.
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
- **`run` on a paused job runs nothing and usually looks like success.** `hermes cron run` prints `Triggered job` and
  exits with `0`, the tool answers `success: true`. Read on: `Job is paused/disabled; resume it before running.` on the
  last line, `executed: false` with `execution_skipped` under `job` in the tool's answer.
- **"Run it once" is not "switch it on".** `resume` brings the whole schedule back, and a slot missed during the pause
  may fire at once: a `run` after it makes a second report. For one run of a paused job ask whether the schedule may
  come back; resume, look at `hermes cron runs <id>`, run only if nothing has started, then pause again if it was to
  stay paused.
- **No date-based resume for recurring jobs.** `resume --at` and `--run-now` re-arm one-shots only.
- **Cron sessions cannot schedule.** The `cronjob` toolset is off inside cron runs
  (`cron.allow_agent_scheduling: false`); `messaging` and `clarify` are always off. A cron run that
  "resumed" another job in text did nothing.
- **Pinned models skip fallback.** A job with `model`, `provider` or `base_url` set ignores
  `hermes model` and does not use the global fallback chain; unpinned jobs follow `cron.model`, if set,
  otherwise the main model.
- **An empty toolset list is a zero-tool job.** Since 0.21.6 `enabled_toolsets: []` keeps the agent
  without any tools; it no longer clears the restriction. Omitting the field on update keeps the current
  list. Neither the tool nor the CLI removes it, and since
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
  not a bug. The built-in check still calls it and a `cancelled` run "last run failed"; the doctor turns that
  into a note when nothing else was reported.
- **A failed run may come back by itself.** When a recurring job never reached its model, Hermes may run it again after 5,
  15 and 30 minutes and send no failure notice meanwhile. After 1.1.2 that covers a provider that answers only with server
  errors, overload or timeouts too, and one-time jobs that may run late (`catch_up`). Not every such job gets a re-run:
  the doctor names the planned time. If it does, do not run the job by hand before it; if it does not, none is coming.
- **A lost run leaves no trace on the job.** When the process of a run dies, the job keeps the status of the run before
  it. The doctor reports "the latest run has no result": find out what it had already sent or changed before you run it
  again.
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

- `completed` with `delivered` — the target accepted the result. "Last delivery unverified", or a filled
  `job.last_delivery_unverified`, means that the platform gave no evidence: look in the chat. It speaks of the latest
  delivery only, so its absence proves nothing about an earlier run;
- `suppressed` — intended silence or `local`; `queued` — not there yet, check again later;
- `failed` or `not_configured` — it did not arrive. On 1.0.8+ `hermes cron runs <id>` tells a refusal from a
  send that was cut off and may have arrived: do not resend the latter blindly;
- a `failed` run with `delivered` — the failure notice arrived, not the result;
- no such run or no `delivery:` — nothing is confirmed.

Report a delivery as done only in the first case. Field and CLI reference:
`references/reference.md`; symptom runbook: `references/troubleshooting.md`.
