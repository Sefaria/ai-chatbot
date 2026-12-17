# Profile and Instructions personalization (phase-1 POC, lab deployments only)

A signed-in user gets a Profile LA writes from their own prompts and Instructions they type; both
are used in answers and managed from Sefaria's Settings. Everything sits behind `gate.py`:
`PERSONALIZATION_OVERRIDE_ENABLED`, `PERSONALIZATION_OVERRIDE_ALLOW_ALL`, a non-production
`ENVIRONMENT`, and a signed-in (non-`anon:`) user id.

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
