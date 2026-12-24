# Profile and Instructions personalization (phase-1 POC)

A signed-in user gets a Profile LA writes from their own prompts and Instructions they type; both
are used in answers and managed from Sefaria's Settings. Everything sits behind `gate.py`, which
admits a signed-in (non-`anon:`) user id on one of two paths:

- **Production switch** `PERSONALIZATION_ENABLED=true`: every signed-in user, in any environment,
  production included. Turned off in production, it is the kill switch: the settings endpoint is 404
  and answers are unpersonalized (on a lab host with the override flags set, the lab path stays up).
- **Lab path** `PERSONALIZATION_OVERRIDE_ENABLED=true` with `PERSONALIZATION_OVERRIDE_ALLOW_ALL=true`
  and a non-production `ENVIRONMENT`. This is the only path that shows the lab controls.

The lab controls (testing switches, Run Now, health, the recent-runs and job-state diagnostics,
the profile-used line, the injected text in trace metadata, `labCompare`) need `gate.lab_enabled()`:
`PERSONALIZATION_LAB_SEED=true` on a non-production `ENVIRONMENT`. They are refused in production and
beta, and when `ENVIRONMENT` is unset, whatever the other flags say.

## Known limits at launch

**Instructions skip the guardrail, on purpose.** They are inserted into the system prompt on every
turn without a guardrail check. A check per turn would add a model call and its latency to every
personalized answer, and could refuse harmless style preferences. What bounds them instead: the
300-character cap, `escape_block` (the text can't open or close a tag), and the fixed
`USER_INSTRUCTIONS_NOTE` after the block. A learner can only steer their own assistant. Planned: run
the guardrail once when Instructions are saved, and keep a Braintrust set of hostile Instructions as a
regression baseline.

**Background jobs run on in-process thread pools, as a stopgap.** The Profile job (`runtime.py`) and
the hidden plain answer (`plain_shadow.py`) use process-wide `ThreadPoolExecutor`s with their own
queue logic (per-user ordering, de-duplication, a database job lock, quotas, a daily cap). Each
gunicorn worker and pod has its own pools; queued work is lost on restart or deploy; there are no
retries, dead-letter or queue-depth metrics beyond the run rows. Lost Profile work is picked up by the
next reply or the nightly job. Don't build new background work on these pools: they are to be
replaced by a real queue (this service's own Celery, or a Postgres-backed queue).

## Environment variables

| Variable | Default | Production sets | What it does |
|---|---|---|---|
| `PERSONALIZATION_ENABLED` | off | not set until the release decision | Production switch: Profile and Instructions for every signed-in user. Off is the kill switch. |
| `PERSONALIZATION_OVERRIDE_ENABLED` | off | off | Lab path: with `_ALLOW_ALL`, admits users on a non-production `ENVIRONMENT`. |
| `PERSONALIZATION_OVERRIDE_ALLOW_ALL` | unset | unset | Lab path: must be `true` for the lab path to admit users. |
| `PERSONALIZATION_LAB_SEED` | unset | unset | Shows the lab controls. Only honoured on a non-production `ENVIRONMENT`. |
| `PERSONALIZATION_EVERY_MESSAGE` | off | not set until the release decision | Queues the Profile job after every successful reply, for every signed-in user, in any environment. Off: the nightly run and Run Now build the Profile. |
| `PERSONALIZATION_TRACE_INJECTED` | off | on (decided 2026-12-24) | Records the Profile and Instructions text each personalized turn injected in its trace metadata (`profile_injected`, `instructions_injected`), in any environment. Off: only the lab path records them. |
| `PERSONALIZATION_EDIT_BRAINTRUST_PROJECT` | unset | `LA Profile Edits` (decided 2026-12-24) | Names a Braintrust project for "Update profile" edits, one trace each: the request, the Profile before and after, the model's reply, outcome and cost, under the hashed user id. A request the never-store checks refuse keeps only its codes. Unset: edits are not traced. Chat traces keep their own project. |
| `ENVIRONMENT` | unset | `prod` | Deployment name. Unset or a production value refuses the lab controls. |

## Configuration

The tunables live in `config.py`: one frozen `PersonalizationConfig`, built once at startup from these
variables (`settings.PERSONALIZATION`) and read through `config.get()`. Unset or empty keeps the
default, which is today's value. A value that does not parse, is out of range, or breaks a rule
between fields (`JOB_DEADLINE` at least 30 s under `LOCK_STALE_SECONDS`, `MODEL_TIMEOUT` not over
`JOB_DEADLINE`, `PROFILE_RETRY_WORDS` under `PROFILE_MAX_WORDS`, `UPDATE_MAX_TOKENS` at least 10 times
`PROFILE_MAX_WORDS`) stops startup with one error listing every problem.

| Variable | Default | Range | What it sets | Restart needed? |
|---|---|---|---|---|
| `PERSONALIZATION_MODEL` | `GUARDRAIL_MODEL` | non-empty | Model for the job, chat-to-edit and checks | yes |
| `PERSONALIZATION_MODEL_TIMEOUT` | 20 | 1-120 | Seconds per model call | yes |
| `PERSONALIZATION_JOB_DEADLINE` | 120 | 10-3570 | Seconds for all of one job's model calls | yes |
| `PERSONALIZATION_MODEL_RETRIES` | 2 | 0-5 | Retries of a transient API error per call | yes |
| `PERSONALIZATION_LOCK_STALE_SECONDS` | 300 | 60-3,600 | Age at which a held job lock is stale | yes |
| `PERSONALIZATION_UPDATE_MAX_TOKENS` | 3,000 | 500-8,000 | max_tokens of the Profile update call | yes |
| `PERSONALIZATION_EDIT_MAX_TOKENS` | 900 | 200-4,000 | max_tokens of the chat-to-edit call | yes |
| `PERSONALIZATION_MAX_PROMPTS` | 150 | 10-500 | Prompts per Profile update | yes; also edit the prompt chapters |
| `PERSONALIZATION_MAX_PROMPT_CHARS` | 1,000 | 100-4,000 | Characters kept per prompt | yes |
| `PERSONALIZATION_ABANDONED_TURN_MINUTES` | 15 | 1-120 | Minutes before an unanswered turn's prompt is read anyway | yes |
| `PERSONALIZATION_PROFILE_MAX_WORDS` | 150 | 50-400 | The Profile stays under this many words | yes; also edit the prompt chapters |
| `PERSONALIZATION_PROFILE_RETRY_WORDS` | 120 | 20-399 | Target words when a reply was too long | yes |
| `PERSONALIZATION_PROFILE_MAX_DYNAMIC` | 4 | 0-8 | Dynamic (non-core) sections at most | yes; also edit the prompt chapters |
| `PERSONALIZATION_MAX_INSTRUCTIONS` | 300 | 50-300 | Characters of Instructions | yes |
| `PERSONALIZATION_MAX_EDIT_REQUEST` | 300 | 50-2,000 | Characters of a chat-to-edit request | yes; also edit the prompt chapters |
| `PERSONALIZATION_JOB_PER_HOUR` | 10 | 0-1,000,000 | Profile jobs per user per hour | yes |
| `PERSONALIZATION_JOB_PER_DAY` | 300 | 0-1,000,000 | Profile jobs per day, whole site | yes |
| `PERSONALIZATION_NIGHTLY_PER_DAY` | 300 | 0-1,000,000 | Nightly runs per night, whole site | no for the nightly job (next run); yes for web pods |
| `PERSONALIZATION_EDIT_PER_HOUR` | 10 | 0-1,000,000 | Chat-to-edit calls per user per hour | yes |
| `PERSONALIZATION_EDIT_PER_DAY` | 300 | 0-1,000,000 | Chat-to-edit calls per day, whole site | yes |
| `PERSONALIZATION_NIGHTLY_ACTIVE_DAYS` | 30 | 1-365 | Never-run users must be active this recently | no for the nightly job (next run); yes for web pods |
| `PERSONALIZATION_NIGHTLY_MAX_MINUTES` | 240 | 0-1,440 | Minutes one night may run (0: none) | no for the nightly job (next run); yes for web pods |
| `PERSONALIZATION_POOL_WORKERS` | 2 | 1-16 | Background job threads per web process | yes |
| `PERSONALIZATION_RECENT_RUNS` | 10 | 1-50 | Runs listed in the lab diagnostics | yes |
| `PERSONALIZATION_PLAIN_SHADOW_RATE` | 1.0 | 0-1 | Share of personalized turns that get a hidden plain answer (0: off) | yes |
| `PERSONALIZATION_PLAIN_SHADOW_PER_DAY` | 3,000 | 0-1,000,000 | Hidden plain answers per day, whole site | yes |
| `PERSONALIZATION_PLAIN_SHADOW_WORKERS` | 2 | 1-8 | Hidden plain answer threads per web process | yes |
| `PERSONALIZATION_PLAIN_SHADOW_QUEUE` | 8 | 0-100 | Hidden plain answers waiting per web process; more are dropped | yes |
| `PERSONALIZATION_PLAIN_SHADOW_TIMEOUT` | 300 | 30-900 | Seconds one hidden plain answer may run | yes |

Restart: the web pods read the variables once, so a change needs a rollout. The nightly CronJob is a
new process each night and picks a change up at its next run. The switches in the table above
(`PERSONALIZATION_ENABLED`, `_EVERY_MESSAGE`, the lab flags) and `PERSONALIZATION_NIGHTLY_ENABLED`
are not part of the config; the nightly switch is read at call time.

The prompt chapters state four of these numbers in words (prompts per update, the word limit, the
dynamic-section cap, the edit request length). `test_config.py` checks the bundled chapters against the
defaults; changing one of those variables means editing the chapter and pushing it to Braintrust too.
`MAX_INSTRUCTIONS` cannot go above 300 without a migration (the column is `varchar(300)`); the settings
`get` returns it as `instructions.maxLength` for the Settings page.

Not configurable, on purpose: the never-store lists, the sensitive-topic patterns and check prompts
(a privacy guarantee, changed only through review), and the core slots, origins and reason codes
(a contract with the frontend).

A later remote source (not built) would plug in at `config.load()`: its `{variable: value}` mapping
merged over the environment goes through the same parsing and validation, the new object replaces
`settings.PERSONALIZATION` in one assignment, a bad value keeps the last good config, and only fields
marked `remote_ok` are taken (`POOL_WORKERS` is read once per process and stays env-only).

Profile jobs are capped by `PERSONALIZATION_JOB_PER_HOUR` (10 per user, checked in `quota.py`) and
`PERSONALIZATION_JOB_PER_DAY` (300 for the whole site). A run over a cap makes no model call and
leaves a run row with status `over_limit`. With `PERSONALIZATION_EVERY_MESSAGE` on for all users,
raise the daily cap first.

One job's model calls (update, correction retry, never-store checks) share one deadline
(`PERSONALIZATION_JOB_DEADLINE`, 120 s, under the lock's 300 s stale time). Only transient API errors
(429, 5xx, timeouts) are retried, at most `PERSONALIZATION_MODEL_RETRIES` (2) times with backoff; the
SDK's own retries are off. The run row's cost and tokens cover every call, the checks included.

The lab testing switches (`show_plain_response`, `update_every_message`) default off, and the settings
API returns them only on a lab deployment.

Tracing (`tracing.py`): a job span carries the trigger, a hash of the user id, the run id, status
and cost. A turn's trace carries `profile_sections` (core slot keys, `dynamic` for the rest),
`profile_chars`, `instructions_present` and `profile_last_update` (the user's newest run status and
cost), and gets `profile_update` when the job it triggered finishes. No Profile text, outside the lab.

Both switches are read at call time. A chat turn never fails or waits for any of this: queueing is
asynchronous and a failure gives an unpersonalized answer.

| Module | Holds |
|---|---|
| `core_slots.py` | The eight core Profile slots |
| `profile_store.py` | All reads and writes of settings, sections and writer runs |
| `settings_api.py` | The settings endpoint (skeleton) |
| `runtime.py` | What a turn gets from personalization; the background queue |
| `plain_shadow.py` | The hidden plain comparison answer (see below) |
| `config.py` | The tunables (see Configuration) |
| `quota.py` | Job cost limits and single-flight locks (`LabQuota`, `LabJobLock`) |
| `llm.py`, `parsing.py`, `signals.py` | Model clients, JSON and text helpers, the sensitive screen and language signals |

Prompt chapters live in `chat/V2/prompts/chapters/` (`personalization_answer`, `profile_update`,
`profile_alter`) and load through `load_chapter(name)`.

The schema is one migration, `0016_personalization`, squashed from the POC's twelve (0016-0027). It
keeps `replaces`, so a database that ran the old twelve records it as applied and runs nothing.

The A/B harness and the anonymized real-data loader used to evaluate the writer are on the
`research/p13n-ab-harness` branch, not in this tree.

## Nightly update (`manage.py personalization_dream`)

Runs the Profile job once per due user, in this order: users with a Profile run before (oldest run
first), then never-run users active in the last `PERSONALIZATION_NIGHTLY_ACTIVE_DAYS` days (default
30; so the first night is not the whole history), most recently active first, ties by user id.
Logged-out (`anon:`) ids are never served. Each user is screened just before their run.

It draws on the nightly pool (`PERSONALIZATION_NIGHTLY_PER_DAY`, default 300), checked before each
user so a full pool costs no model call. It stops when the pool is empty or after
`PERSONALIZATION_NIGHTLY_MAX_MINUTES` (default 240). A user's unexpected error is counted as
`exception` and the night goes on. The last line gives `due`, `unserved` (due users not run, plus
candidates not reached, which may not be due) and `not_screened`. The command exits non-zero only
when every attempted user failed. `--dry-run` prints the same counts and runs no model.
In Braintrust a night is one `personalization-nightly` span with a `personalization-job` span per run
and a summary (served, applied, no change, rejected, failed, over limit, busy, unserved, cost); the
log has one line at the start and one at the end.

## Hidden plain comparison answer (`plain_shadow.py`)

After a personalized turn (Profile and/or Instructions injected) has streamed its answer, the server
runs the same question once more without personalization, in the background, so each personalized
answer has a plain answer to compare with in Braintrust. The user never sees it: it is not saved as
a ChatMessage, so it is not in history, recover or summaries, and the Profile job never reads it.

When: only on the production switch (`PERSONALIZATION_ENABLED`; the lab path is not shadowed), for a
signed-in user, on a turn that was personalized and answered successfully, with Braintrust logging
on. Never for a load test (`isLoadTest`) or a thread whose tracing is suppressed (`tracing_guard`).
It is queued after the final SSE event has been handed to the client, so it cannot delay the answer.

How: the same agent pipeline as a turn (guardrail, router, tools, the same core prompt slug, summary
and page context), with the Profile and Instructions removed and `read_only` set: the tools that
change the user's account (`create_source_sheet`, `update_source_sheet`, `update_topic_prompt`)
refuse, so a sheet is never created twice. A sheet-making question therefore gets a plain answer
that says it could not make the sheet.

Limits, in this order:

| Check | Where | When it fails |
|---|---|---|
| `PLAIN_SHADOW_RATE` | request thread; a hash of the turn's trace id, so deterministic | `not_sampled` (rate 0: nothing at all) |
| Pool and queue (`WORKERS` + `QUEUE` slots per process) | request thread, non-blocking | `dropped` |
| `PLAIN_SHADOW_PER_DAY` (`LabQuota`, scope `plain_shadow`, UTC day) | worker, before any model call | `over_limit` |
| `PLAIN_SHADOW_TIMEOUT` | worker; cancelling stops the SDK subprocess | `timeout` (with `aux_cost_usd`) |
| Any exception | worker | `failed` with `error` (the exception class) |

Changing the rate needs no code change, but it is an environment variable read once at startup, so it
needs a rollout of the web pods (as every value in the Configuration table). Rate 0 is the quick off
switch; `PERSONALIZATION_ENABLED` off stops it with the rest of personalization.

Tracing: the plain answer is its own trace (root span `chat-agent`), tagged `plain_shadow`, with
`metadata.plain_shadow = true`, `metadata.pair_trace_id` (the personalized turn's root span id), the
same `user_id`, `session_id` and `turn_number` as the turn, `personalized = false`, the model, the core
prompt id and version, `metrics.latency_ms` and the SDK cost (`metrics.total_cost_usd`). When it ends,
its root span gets `metrics.plain_shadow_cost_usd` (agent plus guardrail and router), and the
personalized turn's trace gets `metadata.plain_shadow` (`status`, `trace_id`, `cost_usd`,
`latency_ms`, `model`, `refused`, or `error`) and `metadata.plain_shadow_trace_id`, merged as
`profile_update` is.

Shadow spend per day (Braintrust SQL). Every LLM span in a shadow trace counts, timed-out and failed
runs included, because the root span carries `plain_shadow = true` from its first log:

```sql
SELECT day(to_datetime(trace_start)) AS day, count(*) AS runs, sum(trace_cost) AS cost_usd
FROM (
  SELECT root_span_id,
         min(metrics.start) AS trace_start,
         any_value(CASE WHEN is_root THEN metadata.plain_shadow END) AS plain_shadow,
         sum(estimated_cost()) AS trace_cost
  FROM project_traces('<project id>')
  WHERE created > now() - interval 30 day
  GROUP BY root_span_id
) AS per_trace
WHERE plain_shadow = true
GROUP BY 1 ORDER BY 1 DESC
```

For completed runs, `metrics.plain_shadow_cost_usd` on the shadow root (and `metadata.plain_shadow.cost_usd`
on the turn) is the exact cost the server computed, guardrail and router included.

Outcomes per day (done, dropped, over_limit, ...): group the personalized turns' root spans by
`metadata.plain_shadow.status`.

Cost and load: at rate 1 every personalized turn costs about two answers. Each run starts its own
Claude Agent SDK subprocess, so a web process runs at most `WORKERS` (2) extra subprocesses and keeps
at most `QUEUE` (8) waiting; a run waiting in the queue holds only its request. Runs still queued when
a pod stops are lost (they are a sample, not a record).

