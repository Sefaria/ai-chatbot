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

## Environment variables

| Variable | Default | Production sets | What it does |
|---|---|---|---|
| `PERSONALIZATION_ENABLED` | off | not set until the release decision | Production switch: Profile and Instructions for every signed-in user. Off is the kill switch. |
| `PERSONALIZATION_OVERRIDE_ENABLED` | off | off | Lab path: with `_ALLOW_ALL`, admits users on a non-production `ENVIRONMENT`. |
| `PERSONALIZATION_OVERRIDE_ALLOW_ALL` | unset | unset | Lab path: must be `true` for the lab path to admit users. |
| `PERSONALIZATION_LAB_SEED` | unset | unset | Shows the lab controls. Only honoured on a non-production `ENVIRONMENT`. |
| `PERSONALIZATION_EVERY_MESSAGE` | off | not set until the release decision | Queues the Profile job after every successful reply, for every signed-in user, in any environment. Off: the nightly run and Run Now build the Profile. |
| `ENVIRONMENT` | unset | `prod` | Deployment name. Unset or a production value refuses the lab controls. |

Profile jobs are capped by `PERSONALIZATION_JOB_PER_HOUR` (10 per user, `quota.py`) and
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
