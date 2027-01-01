# Runbook: cron misbehaves

Do not edit the schedule until you know which layer broke.

## Order of checks

1. **Scheduler.** `cron-doctor.py` and `hermes cron status`: is the heartbeat fresh and is the gateway
   running? If the gateway does not tick, fixing one job will not help.
2. **Job record.** `enabled`, pause markers (`state=paused`, `paused_at`), schedule, `next_run_at`. A record
   with `enabled=true` and a pause marker does not run, although `cron list` shows it as scheduled.
3. **Execution attempt.** `hermes cron runs <id>` or `cron-doctor.py --job <id>`: did the scheduler try to
   run the job, and how did it end?
4. **Delivery.** The run's `delivery_outcome`, `last_delivery_error`, saved output and the log. A
   successful run does not prove that the delivery target is right.
5. **Other writers.** A deployment, a config sync or a human operator can rewrite `jobs.json` after your
   change.

## Symptoms

**The job did not fire.** Heartbeat first, then `next_run_at`, then `runs`: since 0.22.6 a `missed ×N` row
there means the scheduler skipped those slots (downtime past the catch-up window). `state=error` needs
`last_error` read; do not resume it blindly. `last_status=blocked_config` means preflight found no provider
key, skill or delivery platform; no LLM call was made and one alert was sent. `last_status=error` with a
future `quota_hold_until` means the provider reported an exhausted quota and Hermes postponed the run until
it recovers — not a bug. Until then its failure streak, its open incident and the "last run failed" of the
built-in check are notes in the doctor; an incident with another error stays a finding.

**A job shows an error, but no failure notice came.** When a run never reached its model, Hermes may plan a re-run (after 5,
15 and 30 minutes) and keep quiet until the last one. If `cron-doctor.py --job <id>` names a time, wait for it. If it
does not, no re-run is coming: jobs with a pre-check script or a monitor get none, nor does one whose next slot comes
first. Then look at `failure_deliver` and at the incidents: a repeated error is not announced again for 6 hours.

**The doctor says that the latest run has no result.** The process of that run ended before Hermes could record how it
went: a crash, a restart, a killed worker. The job itself still shows the run before it. Look at what that run was to
send or change, then decide whether to run the job again; the finding goes with the next run that ends.

**`cron run` says "Triggered job", but nothing ran.** The job is paused or disabled: the last line of the output says `Job is
paused/disabled; resume it before running.`, although the exit code is `0`. `resume` switches the whole schedule back on
and may fire a missed slot at once: agree on that with the person, and check `hermes cron runs <id>` before you run it too.

**A job appeared that neither the person nor the agent asked for.** Since 1.1.2 Hermes may offer to repeat a task it has just
finished, in the CLI, TUI or Desktop; the person allowed that card. Pause or remove the job like any other;
`cron.proactive: false` stops the offers.

**The agent said "scheduled", but there is no such job.** Since 1.1.0 the agent's own new jobs and changes may wait
for a consent card. `proposed: true` in the tool's answer means that the job was only suggested, `declined: true` that
the card was refused, not answered in time or withdrawn; in both cases nothing was saved. Ask the person whether they still
want the job. Do not create it through the CLI to avoid the card.

**A one-off reminder never came.** Hermes keeps a one-shot after its run as `completed`, switched off. The
doctor reports a failed or undelivered one for a day, and with `--job <id>` at any time; the built-in
`hermes cron doctor` looks at active jobs only. Fix the cause, then `hermes cron resume <id> --at <ISO>`. When
the job is gone altogether, look for its run before you create it again: `hermes cron runs` without an id still lists
it. `missed` means that the scheduler was down at that time (a one-shot late by more than two minutes is removed):
create it again, with `--catch-up on` if late is better than never. `completed` means that it ran: a finished one-shot
is removed after seven days (`cron.completed_retention_days`), and a second one would do the work twice. No run at all
proves nothing: check the profile, and ask the person.

**The doctor says that a schedule has no expression, interval or time.** A hand edit or a sync damaged
`schedule` in `jobs.json`. The next run may still be there, the one after it will not. Set the schedule again
with `hermes cron edit <id> --schedule …`.

**No job fires, the heartbeat is fresh.** Check the cron store: on a full disk (`ENOSPC`), a read-only
mount (`EROFS`) or wrong permissions (`EACCES`) Hermes 0.21.6+ does not run a job whose run it cannot
record. `hermes cron status` leads with "Cron store is NOT writable", `hermes doctor` warns below 100 MB
free, and the doctor of this skill reports both. Free space or fix the mount and permissions; no restart
is needed, and each job that stayed due fires once on the next tick.

**Script jobs fire, agent jobs do not (an external scheduler runs `hermes cron tick`).** Since 0.22.4 a tick outside
the gateway runs agent jobs only while a gateway is ready; otherwise each one gets `last_fire_error`
`Skipped: the gateway is not running …` (or `… is starting …`), no run is recorded and the slot is not
spent. The doctor reports two or more such jobs as one fault. Check `hermes gateway status`, start the
gateway (`hermes gateway start`, or `hermes gateway install` for a service) and leave the jobs alone; the
error clears on each job's next successful run.

**A job paused itself.** Since 0.22.4 Hermes pauses a job when it cannot verify that the gateway admitted a
fire; `paused_reason` starts with `Cron execution unverified`, `unknown_execution:`, `Canonical cron
unknown` or `cron admission identity conflict`, and the run is `unknown` in `hermes cron runs <id>`. The
fire may have run already. Hermes may resume the job itself once the run is reconciled; if it stays
paused, read the run and its output, then resume deliberately. A one-shot past its time needs
`resume --at`.

**A job says it has no terminal, files, browser or MCP server.** Since 1.1.0 a job that the agent creates without naming
toolsets, and that only messages the person, gets read-only tools. `cron-doctor.py --job <id>` shows them under `tools:`. Send
the complete list with `update`, because it replaces the stored one: the toolsets the job has, `no_mcp` included unless
the job needs MCP servers, plus the missing one. The person gets a card for that change.

**A job lost all its tools.** Since 0.21.6 `enabled_toolsets: []` means "no tools", not "default tools".
List the toolsets the job needs with `update`; no tool argument, CLI flag or (since 0.23.2) dashboard save
removes a stored `[]`, so to get the default set back, recreate the job.

**The tick runs but fails.** `hermes cron status` and the doctor show the last tick error from
`ticker_last_error` (a locked database, a broken `jobs.json`, a full disk). Fix that error; the file
disappears after the next good tick.

**The job is not in the list at all.** In a named profile jobs live in `~/.hermes/profiles/<name>/cron/`.
Run `hermes -p <name> cron list` and `cron-doctor.py --profile <name>`. After `hermes profile use <name>` both
commands go to that profile without the flag; the doctor's first line says which one it read.

**A run stopped half way with a loop warning.** The unattended loop guardrail ended it: one tool failed 8
times (before 0.23.6 also after 5 identical calls). Read the run output, fix the failing call or the prompt,
then `run` it.

**Every tool call of a run was refused.** Since 0.23.6 such a run is `failed` with "Every tool call in this run
was refused before it ran". Look at the approval policy, the plugins and the toolsets of the job.

**Many jobs fail with the same error.** The doctor groups it ("the same error failed N jobs in the last
24 h"). It blames the scheduler or its host only for errors that name them: a failed dispatch, a full disk, a
read-only mount. Any other shared text is a hint at a common cause, not a proof: compare the model provider,
the API, the credential, the script and the target of these jobs first.
A known case on systemd installs: since 0.21.3 Hermes starts every cron run outside the gateway through
`systemd-run --user --scope`, which needs the gateway user's systemd manager. Without lingering that
manager lives only while someone is logged in, so runs fail whenever the last SSH session closes and work
again after a login — `Restart-safe cron worker dispatch failed: cron external worker exited before
ownership acknowledgement (exit 1)`. Check `loginctl show-user <user> -p Linger` and
`/run/user/<uid>/bus`; the fix is `loginctl enable-linger <user>`, run as root. 0.21.3 cached the probe for the
process lifetime and opened no incident; 0.21.5 re-probes and names the lost bus; an incident and a
failure notice for this case arrived after 0.21.5 (#123401). By default a gateway without that manager now
runs jobs without the scope, which a gateway restart can then interrupt; `cron.require_restart_safe_scope: true`
makes them fail instead. Since `last_status` and `failure_streak`
reset on the next good run, a daily job that missed three nights can look healthy by morning — read the
run history (`cron-doctor.py --job <id>`, `hermes cron runs <id>`), `last_failure` (0.21.6+) and the
gateway log.

**The job fired at the wrong time.** A catch-up after a gateway restart (`cron.catch_up_missed`, or since
0.22.6 the job's own `catch_up` and `grace_minutes`) or after `resume`: a slot missed while paused fires
once. A job with its own `timezone` (0.22.6+) reads its schedule in that zone, not the profile's. A re-run 5, 15 or 30 minutes after a network error is the
built-in retry for an unreachable model. Compare the run time with restarts and `resume`, not only with the
cron expression. When summer time ends, a job with a fixed time inside the repeated hour could fire twice up to 1.1.2; later
versions fire it once. A start up to an hour late at the same offset every time is the job's own `jitter_seconds`
(1.0.8+).

**The message arrived twice.** Usually the prompt asked the agent to "send" it and the scheduler delivered
the reply as well. Remove "send" from the prompt and keep one delivery path; use script-only for fixed text.

**`delivery_queued` or `queued` never clears.** Before 0.22.4 a queued delivery was never written back.
Since 0.22.4 a drain replaces it with the real outcome, so one that stays for an hour points at the
gateway or at the run itself (`hermes cron runs <id>`); it does not prove the gateway is down.

**A bot-chat delivery is `queued` with `target profile not running` or `target owner busy`.** The message is
parked, not lost: Hermes hands it over once the target profile's gateway runs and is free. Start the target
profile; do not resend. If the built-in `hermes cron doctor` calls this delivery not delivered, that line is
expected; judge its other lines.

**A job's delivery error stays although the job is fine.** Since 1.0.0 a silent run keeps
`last_delivery_error`: nothing was sent, so nothing proved that the target works. The next delivered message
clears the error and closes the delivery incident. Check the target with a run that has something to say.

**A Desktop or Web chat created the job, but no message comes.** Since 0.23.6 such an agent job delivers to
`inbox` by default. Open the Inbox of the app, or set `deliver` to the chat where the message belongs.

**The message went to the wrong place.** Expand `deliver: origin` into the actual chat/thread. Origin is
where the job was created, not its audience. A job without an origin, and a bare platform name, go to a home channel.

**Failure notices flood a shared chat.** Set `failure_deliver` (another target or `local`). A repeated
alert for the same error comes once per `cron.failure_repeat_alert_hours`; `hermes cron incidents ack <id>`
silences it for good.

**Silence instead of a watchdog alert.** Empty stdout of a script-only job, `wakeAgent=false` of a
pre-check, unchanged monitor output and a `[SILENT]` reply are all intended silence. Test the positive case
with an artificially triggered alert condition. A monitor whose output contains a timestamp, on the
contrary, wakes the agent on every tick.

**The script does not start.** "Blocked: script path resolves outside the scripts directory" — the script
must live in the profile's `~/.hermes/scripts/`. "Script not found" — every profile has its own scripts
directory.

**The job answered with another model or failed without fallback.** An unpinned job takes the main model at
fire time (or `cron.model`) — after `hermes model`, cron jobs change too. A pinned job (`model`/`provider`/
`base_url`) ignores that and does not use the global fallback: when its provider is down, the run fails or
is held.

**A removed or disabled job came back.** There is a persistent writer. Find the configuration source and
change it together with the runtime; removing the job from `jobs.json` alone is not durable.

**`/cron pause` (or any change) from Desktop or the TUI is refused.** Since 0.22.4 only the gateway that
owns the cron store changes it; viewers may only read (`/cron`, `/cron list`). Use `hermes cron …` on the
host or the owning chat.

**`hermes cron create` refuses a script: "not a shell command line".** Since 0.22.4 `script` must name a
file under the profile's `scripts/`. Write the command into a file there and pass its name.

**An LLM job "resumed" or "removed" other jobs, but nothing changed.** A cron session has no `cronjob`
toolset (`cron.allow_agent_scheduling: false`): the model answers in text without a tool call. Make such
changes from outside, or with a script-only job.

## What to attach to an incident report

- id, name and normalized schedule;
- expected and actual time/target;
- `enabled`, `state`, `next_run_at`, `last_status`, `last_error`;
- the `hermes cron runs` entry with `delivery_outcome` and the delivery log lines;
- open incidents (`hermes cron incidents`);
- gateway restart and config sync times, if any.
