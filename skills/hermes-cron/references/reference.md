# Hermes Cron Reference

Upstream Hermes Agent behaviour, checked against the source of 1.1.2 (cron engine, CLI and agent tool). A
version in brackets is the release that brought the behaviour; the oldest supported one is 0.21.5. "After 1.1.2" marks
what the core's main branch had on 2027-01-01 and no release yet: expect it only in a version newer than 1.1.2. Local GitOps layers, chat routing and extra
fields belong in a separate profile skill, not here. On another version, check flags with
`hermes cron <command> --help`.

## CLI

```bash
hermes cron list [--all]                  # without --all: enabled and paused jobs; --all adds disabled
hermes cron status                        # gateway, heartbeat, next run
hermes cron doctor                        # built-in check of active jobs
hermes cron create "in 30m" "Remind me to check the backup" [--name ...]
hermes cron edit <id> --schedule "0 9 * * 1-5"
hermes cron pause <id>
hermes cron resume <id>                   # a paused recurring or one-shot job
hermes cron resume <id> --at <ISO>        # re-arm a COMPLETED one-shot (one-shots only)
hermes cron resume <id> --run-now         # same, for now
hermes cron run <id>                      # a real run now, waits for the result; exit 1 if it ran in place and failed (0.22.4+);
                                          # an extra fire: a future slot and the repeat count stay (0.22.6+), a slot
                                          # already due is used up; a paused job is not run, yet the exit code is 0
hermes cron cancel <id> [--reason ...]    # stop a live run; the schedule stays (0.22.6+)
hermes cron runs [<id>] [--limit 20]      # durable attempt history (alias: history), with what became of each
                                          # run's message (1.0.0+)
hermes cron incidents [--state alerted]   # failure incidents
hermes cron incidents ack <incident_id>   # silence one error signature
hermes cron notepad <id> [list|get|set|delete] [key] [value]
hermes cron remove <id>                   # aliases: rm, delete
hermes cron tick                          # run due jobs once and exit — not a dry run; without a ready
                                          # gateway only no_agent jobs run (0.22.4+), see below
```

`create` flags (`edit` takes the same unless marked, plus `--schedule` and `--prompt` for a new schedule or instruction;
an empty string clears a field):

| Flag | Meaning |
| --- | --- |
| `--name` | human-readable name |
| `--deliver` | `origin`, `local`, `all`, a platform, `platform:chat_id[:thread_id]`, `bot-chat[:profile]`, `room:<room_id>[@profile]` (a Group Chat; wakes only the bots it @mentions, 0.22.7+), `inbox` (the Desktop/Web Inbox, agent jobs only, 0.23.6+); several separated by commas |
| `--failure-deliver` | target for failure notices only; `local` suppresses them |
| `--repeat N` | repeat limit |
| `--skill` | attach a skill (repeatable); `edit` also has `--add-skill`, `--remove-skill`, `--clear-skills` |
| `--script` | a file in `~/.hermes/scripts/`: a pre-check, or the job itself with `--no-agent`; a value with whitespace that names no file (`echo hi`) is refused (0.22.4+) |
| `--no-agent` | no LLM: script stdout is delivered verbatim; `edit` reverses it with `--agent` |
| `--monitor-script` / `--monitor-url` | change detector; mutually exclusive, incompatible with `--no-agent`; since 0.23.2 a URL on a private or internal address is blocked unless `security.allow_private_urls: true` |
| `--continuity` | each run sees its own previous output; `edit` has `--no-continuity` |
| `--workdir` | working directory: its project context files join the prompt, cwd for tools |
| `--model`, `--provider` | pin a model (the agent's tool cannot set this) |
| `--pin` | pin the current main model; `edit` has `--unpin` |
| `--reasoning-effort` | `none` … `ultra` per job |
| `--interpreter` | Python from your own venv for a `.py` script |
| `--paused`, `--paused-reason` | `create` only: save it disabled in one write, with a reason |
| `--timezone` | IANA zone for this job's wall clock instead of the profile's (0.22.6+) |
| `--catch-up on\|off` | missed runs: `on` runs once on return, `off` skips them; overrides `cron.catch_up_missed` (0.22.6+) |
| `--grace-minutes` | catch-up window, 0–1440, for a cron schedule; `0` runs no miss late, beyond the two minutes every slot has (0.22.6+) |
| `--jitter-seconds` | start each cron slot a fixed 0…N seconds late (up to 3600), so jobs with one schedule do not start together; never early, does not move the schedule; intervals, one-shots and manual runs stay exact; `0` clears (1.0.8+) |
| `--wrap-response` / `--no-wrap-response` | header and footer around this job's output, overriding `cron.wrap_response`; `edit` also has `--inherit-wrap-response` (0.23.2+) |

## The `cronjob_manage` tool

The old name `cronjob` still works; the toolset is called `cronjob`. Hermes loads this tool on demand
(`tools.tool_search.defer`): when it is missing from the tool list, call `tool_search` for it first.

Actions: `create`, `list`, `update`, `pause`, `resume`, `remove`, `run`, `cancel` (stops a live run, the
schedule stays). Call `list` before `update`/`pause`/`resume`/`remove`/`run`/`cancel`; never guess ids. `run` happens in the background and returns a
handle; `prompt` with `run` is transient context for that fire only. Fields for `create`/`update`:
`prompt`, `schedule`, `name`, `repeat`, `deliver`, `failure_deliver`, `skills`, `script`, `monitor` (URL or
script path), `no_agent`, `context_from`, `continuity`, `enabled_toolsets`, `workdir`, `attach_to_session`,
`pinned`, `timezone`, `catch_up`, `jitter_seconds` (1.0.8+), `wrap_response` (`on`/`off`/`inherit`); create only: `paused`, `paused_reason`. Clearing on `update`: string fields (`failure_deliver`,
`monitor`, `workdir`, `script`) take `""`; list fields (`skills`, `context_from`) take `[]`; a blank
`name` is ignored, not cleared; `continuity: false` turns continuity off; `jitter_seconds: 0` removes the spread. Since 0.21.6
`enabled_toolsets: []` is an explicit zero-tool allowlist (MCP servers included), not a clear.
Omitting the field on update keeps the stored list, and no tool argument or CLI flag removes it. On create it
means the toolsets of the `cron` platform (`hermes tools`), except, since 1.1.0, for a job that the agent creates and
that only messages the person: that one is saved with the read-only toolsets among `web`, `search`, `x_search`,
`vision` and `session_search` that the platform has enabled, plus `no_mcp` (with none of them enabled: an empty list, no tools), and is marked
`enabled_toolsets_defaulted`. If the platform is narrowed later, such a job narrows too, until someone changes its
list. A non-empty list also gets every enabled MCP server, unless it names servers (then only those) or includes
`no_mcp` (then none). The web dashboard saves an empty toolsets field as no restriction
(so it cannot set `[]`) and clears a non-empty list, but since 0.23.2 it leaves a stored `[]` as it is;
then recreate the job.
`model`, `provider`, `reasoning_effort`, `interpreter` and `grace_minutes` are CLI-only.
Since 1.1.0 an `update` with the schedule the job already has, in any wording (`every 1d` for `every 24h`), changes
nothing and leaves `next_run_at` alone.

### Consent cards (1.1.0+)

Only calls of this tool ask. The `hermes cron` CLI, the dashboard and the Scheduled Jobs page of the Desktop app do not.

| Answer of the tool | Meaning |
| --- | --- |
| `saved_without_card`, `tell_user` | saved; `tell_user` is the line for the person, with `Undo: /cron remove <id>` outside Desktop |
| `success: true`, `proposed: true` | not saved; one card with all jobs proposed in the turn follows the reply |
| `success: false`, `declined: true` | not saved: denied, not answered in time, nobody there to answer, or something changed while the card waited; `error` says which, `deny_reason` holds the person's words |
| `success: false` without `declined` on `update`/`resume` | not saved; `error` says why, for example that the job was changed or removed while the card waited |

- A job that acts outward asks every time: `deliver` or `failure_deliver` outside the person's own chat, a
  `script`, a monitor script, `no_agent`, any tool beyond the read-only set, or MCP servers, which a named list
  without `no_mcp` brings. The card shows the code of the script; if
  the file changes before the answer, nothing is saved.
- "Always allow new jobs" is stored as `cron_create` in `command_allowlist`. It covers only suggested jobs that do
  not act outward, never an edit.
- A job whose first run passed before the answer is not saved; on a card with several jobs the others are.
- A turn that was interrupted or failed drops its proposals.
- A new message instead of an answer withdraws a suggestion card in the CLI, TUI and Desktop. In a messaging chat
  the card stays until it is answered or times out.

## Schedules

| Purpose | Form | Kind |
| --- | --- | --- |
| Once, in 30 minutes | `in 30m`, `in 2h`, `in 1d` | `once` |
| Every 30 minutes | `30m`, `every 30m`, `every hour` | `interval` |
| Days and times in words | `every monday 9am`, `weekdays at 9am`, `every day at 9am` | `cron` |
| Cron expression | `0 9 * * 1-5`; `MON-FRI`, `JAN-DEC` allowed | `cron` |
| Once, at an exact time | `2026-10-01T09:00:00+07:00` | `once` |

Times without a zone and cron expressions use the job's own `timezone` (0.22.6+), otherwise `timezone`
from `config.yaml`; since 1.0.0 that holds for a one-shot time without a zone too. A one-shot more than a couple
of minutes in the past is rejected. After creating a job, compare the computed `next_run_at` with the
expected time.

## Main job fields

| Field | Purpose |
| --- | --- |
| `id`, `name` | identification |
| `prompt` | self-contained instruction for a fresh agent session |
| `schedule`, `schedule_display` | normalized schedule and its label |
| `enabled`, `state`, `paused_at`, `paused_reason` | run permission and pause markers |
| `next_run_at`, `last_run_at`, `last_status`, `last_error` | runtime state |
| `last_delivery_error`, `last_delivery_unverified` | delivery failed / not confirmed by the adapter; since 1.0.0 the error survives silent runs, and only a later send clears it |
| `last_dispatch`, `last_fire_error` | a late or catch-up fire; `{at, detail}` of a fire that was not handed over (e.g. `Skipped: the gateway is not running, …`), cleared by the next successful run |
| `failure_streak` | consecutive failed runs (delivery failures do not count) |
| `last_failure` | `{at, detail}` of the last failed run; survives later good runs (0.21.6+) |
| `quota_hold_until` | end of a quota hold, see Other mechanisms |
| `unreachable_retry`, `oneshot_retry` | `{attempt, at, …}` of a planned re-run: of a recurring job (0.21.6+), of a one-time job (after 1.1.2) |
| `deliver`, `failure_deliver`, `origin` | result target, failure target, where the job was created |
| `skills`, `enabled_toolsets` | the agent's skills and tools |
| `enabled_toolsets_defaulted` | `true`: Hermes chose the read-only toolsets, nobody named any (1.1.0+) |
| `script`, `no_agent`, `monitor_script`, `monitor_url`, `monitor_state` | modes that avoid needless LLM runs |
| `context_from` | job ids whose latest output is injected (own `continuity` lives here too); since 1.1.0 whole up to 100,000 characters for all sources together, at least 8,000 each |
| `model`, `provider`, `base_url` | route pin (`base_url` has no CLI flag: set it in `jobs.json`); empty means `cron.model` or the main model at fire time; a `base_url` needs an explicit `provider` and, for a provider with a stored key, the same scheme, host and port as its endpoint (0.23.6+: `localhost`, `127.0.0.1` and `::1` count as one host) |
| `workdir`, `repeat` | working directory, repeat limit; re-runs after an unreachable model or a crashed dispatch do not count toward it (0.21.6+) |
| `fire_claim`, `run_claim` | scheduler leases — who took the run; never edit by hand |
| `pending_slot`, `last_delivery_queued`, `canonical_completions` | scheduler bookkeeping: a recurring slot handed to the dispatcher, a delivery handed to the queue, ids of completed gateway runs (0.22.4+); never edit by hand |

A job runs when `enabled=true` and it has no pause marker (`state=paused` or `paused_at`). `origin` is
where the job was created, not automatically the right audience.

## Statuses

`last_status`: `ok`; `error` — the run failed; `delivery_failed` — the run succeeded, delivery did not;
`delivery_queued` — the reply waits in the delivery queue (0.22.4+ usually turns it into `ok` or
`delivery_failed` once the gateway drains it); `blocked_config` — preflight found no key,
skill or delivery platform, no LLM call was made; `cancelled` — an operator stopped the run, which
counts as neither a failure nor a success (0.22.6+). A quota hold and a gateway shutdown both store
`error`: the hold adds `quota_hold_until`, the shutdown says so in `last_error`. The built-in
`hermes cron doctor` calls a quota hold and a `cancelled` run "last run failed"; neither is a fault. After 1.1.2 it checks
a `blocked_config` for a missing login or key once more: when the credential works now, it says so and names the next run.

`state`: `scheduled`, `paused`, `completed` (a finished one-shot), `error` (the next run could not be
computed — read `last_error`).

`executions.status`: `claimed`, `running`, `completed`, `failed`, `unknown`, `cancelled`, `missed`. Since
0.22.4 an `unknown` run can still become `completed` or `failed` when its receipt is reconciled. Since
0.22.6 one `missed` row books every slot the scheduler skipped (`missed ×N` in `hermes cron runs`): the
answer to "why did it not fire". The history keeps the newest 1000 finished runs of all jobs together, so a job that runs
every minute pushes a weekly one out; after 1.1.2 each recurring job keeps its newest 30 at least.
`executions.delivery_outcome`: `delivered`, `failed`, `not_configured`, `queued`, `suppressed` (silence or
`local`), `suppressed_acked` (incident acknowledged or already alerted). On a failed run it describes the
failure notice, not the result. `failed` also covers a send that was cut off and may have arrived: since 1.0.8
`hermes cron runs` shows that one as `unknown (may have arrived)`; do not resend it blindly. Since 0.22.4 a drain writes the real outcome over
`queued` (on a completed, failed or unknown run) and books a send whose owner died as `failed`; the job
record follows only while that run is still its latest. A `queued` that stays is a reason to look at
the gateway and the run, not proof that the gateway is down.

Incidents (`cron_incidents`): `detected` → `alerted` → `resolved`/`closed`. The same job with the same
error maps to the same incident; a successful run resolves open ones. Since 1.0.0 a refused delivery opens an
incident per job and target (`failure_type` `delivery_failed`); a good run leaves it open, the next clean send
resolves it. Its notice goes to `failure_deliver`, or to the platform's home channel when that is another chat.
Removing a job does not close its incidents.

A one-shot stays in `jobs.json` after its run as `state=completed`, `enabled=false` with its `last_status`, and
is pruned later. A one-shot missed by more than two minutes (without `catch_up: true`) is removed: only a
`missed` run and a file in its output directory remain.

## Output markers

| Marker | Where | Effect |
| --- | --- | --- |
| empty stdout | `no_agent` | silence |
| last line `{"wakeAgent": false}` | job script | silence, the agent is not woken |
| `[SILENT]` as the whole reply | LLM job | delivery suppressed; it also counts alone on the first or last line, but not inside a sentence; never translate it or mix it with text |
| `[CRON_FAILURE]` on the first line | LLM job | the run is recorded as failed; the text is the evidence |

After 1.1.2 Hermes tells every job's agent to report a check that failed or could not be verified instead of answering
`[SILENT]`, unless the prompt has its own rule for failures ("alert me only after 3 failures in a row"). A reply that is only
an opening `**`, heading or code fence is then recorded as a failed run.

## `cron:` settings in config.yaml

| Key | Default | Meaning |
| --- | --- | --- |
| `catch_up_missed` | `true` | one catch-up run after downtime; `false` skips misses beyond the grace window; a job's own `catch_up` and `grace_minutes` override it (0.22.6+) |
| `allow_agent_scheduling` | `false` | give cron sessions the `cronjob` toolset |
| `proactive` | `true` | the agent is told to propose jobs, and skills and plugins may add suggestions; `false` stops both, but not the consent cards (1.1.0+) |
| `preflight` | `true` | check key, skills and delivery before a run → `blocked_config` |
| `model`, `model_provider` | `""` | model for all unpinned jobs instead of the main one |
| `wrap_response` | `true` | header with the job name and a footer on delivered replies; a job's own `wrap_response` overrides it (0.23.2+) |
| `delivery.notify` | `true` | deliveries with a notification sound (Telegram) |
| `mirror_delivery` | `false` | let users reply to any delivered brief with its context |
| `max_parallel_jobs` | unbounded | due jobs run in parallel per tick |
| `output_retention` | `50` | output files kept per job |
| `script_timeout_seconds` | `3600` | timeout of a `no_agent` script |
| `session_db_timeout_seconds` | `10` | how long a run waits for the session store to open; `0` — no limit |
| `media_send_timeout_seconds` | `300` | time limit for sending one attachment |
| `require_restart_safe_scope` | `false` | without a systemd user session a job runs as a direct subprocess; `true` makes it fail instead |
| `provider`, `chronos` | `""`, — | who decides that a job is due: empty — the gateway's own ticker; `chronos` — the Nous service for gateways that sleep, with its settings under `chronos`. Not the model provider: that is `model_provider` |
| `failure_repeat_alert_hours` | `6` | when to repeat an alert for the same error; `0` — every time |
| `retry_unreachable` | `true` | re-run a recurring job that never reached the model, after 1.1.2 a one-time job with `catch_up` too (see below) |

Model resolution: job pin → `cron.model` → the main model (`model.default`) → since 0.22.5, a claimed
welcome-trial model (`nous/welcome`, only while that trial carries inference; never once a real model
is configured). A pinned job does not use
the global `fallback_providers` chain.

## Other mechanisms

- **Home directory.** `HERMES_HOME`; without it `%LOCALAPPDATA%\hermes` on Windows and `~/.hermes` elsewhere,
  with the value of `HERMES_DATA_DIR_SUFFIX` appended. `hermes profile use <name>` writes the name to
  `active_profile` in that root, and every `hermes` command without `--profile` then goes to
  `profiles/<name>/`, also when `HERMES_HOME` names the root. Not so when `HERMES_HOME` already names a profile
  directory, nor in the terminal of a supervised gateway, which stays in its own home. A name whose profile is
  gone stops every command until `hermes profile use default`. The doctor follows the same rule.
- **Quota hold.** The provider says "retry after N s" and the whole chain is unavailable → `next_run_at`
  is parked until the window reopens; `quota_hold_until` holds that time and `last_status` stays `error`.
  Recurring jobs only; one alert on entering the hold.
- **Unreachable-model retry.** A network error before the first model call → re-runs after 5, 15 and
  30 minutes, then the next regular slot. None is planned when that slot comes first, or when the run was the last one
  `repeat` allows. After 1.1.2 the same goes for a provider outage: every attempt ended in a server
  error (5xx), an overload or a timeout and no model call was completed; rate limits stay with the quota hold, and refusals
  (login, billing, policy) are never retried. Since 0.23.6 a session store that stayed locked before any tool ran
  is retried too, after 1 and 5 minutes. Recurring jobs only (a one-shot has spent its run), except that after
  1.1.2 a one-time job with `catch_up: true` (`--catch-up on`) gets the 5, 15 and 30 minutes too; its `run_at` moves with them. Since 0.23.6 not
  for jobs with a pre-check `script` or a monitor (their trigger may be used up) and not for manual runs. The
  failure alert waits while a retry is pending. Off: `cron.retry_unreachable: false`.
- **Offer to repeat a finished task (1.1.2+).** After a reply that took tools, Hermes may ask the chat's model one short
  question (usage shows it as `routine_offer`) and then the person, on one card, whether to do the task again on a schedule.
  At most one offer per chat. A task whose offer was answered is not offered again, as long as the request has the same
  words; a card nobody answered does not count. Only in the CLI, TUI and Desktop, and for now only in half of the new
  installs that share metrics; never in messaging chats, cron runs or `hermes chat -q`, nor with "Always allow new jobs".
  Off: `cron.proactive: false`.
- **Output of a failed script (after 1.1.2).** The tool's `list` and the result of a manual `run` show the agent only a line such as `Script exited with code 1`
  and point to `hermes cron runs <id>`. The captured output stays in `last_error` and in the history; `hermes cron runs`
  and the doctor of this skill print it, so an agent that reads them sees it.
- **Writing into a job's chat (after 1.1.2).** In Desktop and Web the message starts an ordinary new chat with a copy of the run; the job is
  not run again. In the CLI and TUI, and up to 1.1.2 everywhere, such a message is refused. A run that waits in the Inbox is continued in place, in every version.
- **Gateway guard.** A job that restarts or stops the gateway is rejected at creation.
- **Prompt scan at fire time.** The injection scan runs on create, on update and again at every fire, so
  a stored job can be blocked after an upgrade. A prompt with a `curl` that sends a secret
  variable (`Authorization: Bearer|token $…`, in the URL or the body) is refused for any host, GitHub
  included; use `gh api` or move the call into a `--script`.
- **Runs go through the gateway (0.22.4+).** An agent job is admitted and run by the gateway that owns
  the profile's cron store. A tick outside the gateway (`hermes cron tick` from an external scheduler) runs
  only `no_agent` jobs while no gateway is ready (absent, starting, draining or not answering): the
  others get `last_fire_error` `Skipped: the gateway is <state> …`, no run is recorded and the refused
  slot is not spent. `HERMES_TUI_GATEWAY_URL` skips that readiness check.
- **Auto-pause after an unverified fire (0.22.4+).** When Hermes cannot verify that the gateway
  admitted a fire, it marks the run `unknown` and pauses the job with the error as `paused_reason`:
  `Cron execution unverified; reconcile <journal>: …` (often wrapping
  `unknown_execution: cron admission was not replayed`), `Canonical cron unknown; no automatic
  re-execution` or `cron admission identity conflict`. A later verified receipt may resume the job, but
  only if that exact pause (same `paused_at` and `paused_reason`) is still in place; a one-shot past its
  time stays paused. Before resuming by hand, check `hermes cron runs <id>`.
- **`/cron` in chats and the TUI (0.22.4+).** Bare `/cron` and `/cron list [--all]` read; every change
  runs on the gateway that owns the store, and a viewer connection (Ink TUI, Desktop, ACP) is refused
  with the reason. A message typed into a running cron session is refused with the reason too.
- **Parked bot-chat delivery (0.22.4+).** When the gateway of a `bot-chat:<profile>` target is down or
  starting, the output is parked in `cron/bot_chat_pending/` and a later tick hands it over once. Since 1.0.0
  the same happens when the target refuses for its own state (draining, busy, a full queue). The run is
  `delivery_queued` with outcome `queued`, and `last_delivery_queued` holds the receipt; since 1.0.8 it stays
  so until the hand-over, earlier it could turn `ok` while the output was still parked. The reason reads
  `… queued (receipt …): target profile not running; admitted once it clears` (up to 0.23 `… once it is`).
  Should that text stand in `last_delivery_error`, the built-in `hermes cron doctor` calls it not delivered;
  this doctor names it as parked. `delivered` means that the bot accepted the message, not that it answered; a
  script-only job's delivery stays `queued`. Since 1.0.8, after three refusals on the merits (permission, a missing
  session) the output is booked as failed. A record already `claimed` is never resent.
- **Webhook.** A route `platforms.webhook.extra.routes.<name>.cron_job: <id>` fires an existing job per
  event; the event body becomes transient context for that run.
- **Loop guardrails.** Thresholds are in `tool_loop_guardrails.hard_stop_after`. `same_tool_failure` 8 — one
  tool failing with any arguments — ends an unattended (cron, gateway) run. `exact_failure` 5 — the same call
  failing the same way — and `idempotent_no_progress` 5 — the same read-only call without new results — ended
  it too before 0.23.6; since then the repeat is not executed, the model is told to change course, and the run
  goes on. A sequence of different tools is not affected.
- **Refused tools (0.23.6+).** A run in which every tool call was refused before it ran (a plugin, a guardrail,
  a scope, the approval policy) is recorded as failed.
- **Self-removal.** If a run removes its own job with the tool, its final reply is still delivered. From
  a cron session this is possible only with `allow_agent_scheduling: true`.

## Runtime files

| Path | Contents |
| --- | --- |
| `~/.hermes/cron/jobs.json` | jobs and their runtime state |
| `~/.hermes/cron/executions.db` | attempt history (`executions`) and incidents (`cron_incidents`) |
| `~/.hermes/cron/deliveries.db` | delivery queue through a live gateway |
| `~/.hermes/cron/notepad.db` | job notepads |
| `~/.hermes/cron/output/<job_id>/` | saved run output |
| `~/.hermes/cron/spread_salt` | random value behind the `jitter_seconds` offsets (1.0.8+); never delete, offsets would change |
| `~/.hermes/cron/ticker_heartbeat` | `<epoch> <pid>` of the last tick; the PID is the writer |
| `~/.hermes/cron/ticker_last_success` | time of the last successful tick |
| `~/.hermes/cron/ticker_last_error` | `<epoch>` and the error of a failed tick; removed after the next good tick |
| `~/.hermes/cron/admissions/` | journals of fires handed to the gateway (0.22.4+); kept until reconciled — never edit |
| `~/.hermes/cron/bot_chat_pending/` | parked bot-chat deliveries (0.22.4+); kept as evidence |
| `~/.hermes/scripts/` | job scripts; anything outside is blocked |
| `~/.hermes/logs/agent.log` | scheduler and delivery logs |

On Windows read `%LOCALAPPDATA%\hermes\` for `~/.hermes/`. A named profile keeps the same files under `~/.hermes/profiles/<name>/`. Since 0.22 one gateway per
machine serves all profiles and runs each profile's jobs with that profile's environment and secrets.
