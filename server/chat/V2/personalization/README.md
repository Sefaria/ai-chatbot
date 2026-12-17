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
| `PERSONALIZATION_EVERY_MESSAGE` | off | not set until the release decision | Queues the Profile job after every successful reply, for every signed-in user, in any environment. |
| `PERSONALIZATION_LIVE_TRIGGERS` | off | off | The live triggers (first message of a new chat, idle sweep). Off: the nightly run and Run Now build the Profile. |
| `ENVIRONMENT` | unset | `prod` | Deployment name. Unset or a production value refuses the lab controls. |

Profile jobs are capped by `PERSONALIZATION_JOB_PER_HOUR` (10 per user, `quota.py`) and
`PERSONALIZATION_JOB_PER_DAY` (300 for the whole site; a run over the cap ends `over_limit`). With
`PERSONALIZATION_EVERY_MESSAGE` on for all users, raise the daily cap first.

Both switches are read at call time. A chat turn never fails or waits for any of this: queueing is
asynchronous and a failure gives an unpersonalized answer.

| Module | Holds |
|---|---|
| `core_slots.py` | The eight core Profile slots |
| `profile_store.py` | All reads and writes of settings, sections and writer runs |
| `settings_api.py` | The settings endpoint (skeleton) |
| `runtime.py` | What a turn gets from personalization; the background queue |
| `quota.py` | Job cost limits and single-flight locks (`LabQuota`, `LabJobLock`) |
| `jev.py`, `llm.py`, `parsing.py`, `signals.py` | Jev client, model clients, JSON and text helpers, the sensitive screen |

Prompt chapters live in `chat/V2/prompts/chapters/` and load through `load_chapter(name)`.
The anonymized real-data loader (for writer evidence) is under `tests/support/`.
