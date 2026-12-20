"""Personalization tunables (imported by `settings.py`, so no `chat` imports here): one frozen object, read from `PERSONALIZATION_*` environment variables.

`chatbot_server/settings.py` calls `load()` once at startup and keeps the result as
`settings.PERSONALIZATION`; code reads it through `get()`. A missing or empty variable keeps its
default (today's value). A value that does not parse, is out of range, or breaks a rule between two
fields stops startup with one `ImproperlyConfigured` that lists every problem, so a bad deploy never
takes traffic. Because the object is built once, changing a variable needs a restart of the web pods;
the nightly CronJob starts a new process each run, so it picks a change up at its next run.

Not here, on purpose:
- The gate switches (`PERSONALIZATION_ENABLED`, `_OVERRIDE_*`, `_LAB_SEED`, `_EVERY_MESSAGE`) and the
  nightly switch (`PERSONALIZATION_NIGHTLY_ENABLED`) stay where they are (`settings.py`, `gate.py`).
  The nightly switch is read at call time so it flips without a restart.
- The never-store lists, sensitive-topic patterns and check prompts (`checks.py`, `signals.py`): they
  are a privacy guarantee and change only through code review.
- Core slots, headings, origins and reason codes: they are a contract with the frontend.

The prompt chapters (`chat/V2/prompts/chapters/`, and their Braintrust copies) state some of these
numbers in words. `test_config.py` keeps the bundled chapters in step with the defaults; a deploy
that changes `PROFILE_MAX_WORDS`, `PROFILE_MAX_DYNAMIC`, `MAX_PROMPTS` or `MAX_EDIT_REQUEST` must
also edit and push the chapters (see `CHAPTER_NUMBERS`).

Seam for a later remote source (not built): a source would return a `{env name: string}` mapping,
merged over the environment and passed to `load()`, so it goes through the same parsing and
validation; the new object would replace `settings.PERSONALIZATION` in one assignment and a bad
remote value would keep the last good object. Only fields with `remote_ok` set would be accepted from
it (`ENV_FIELDS` carries the flag); `pool_workers`, `plain_shadow_workers` and `plain_shadow_queue`
are read once per process and stay env-only.
"""

from __future__ import annotations

import math
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, fields
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from chatbot_server.model_defaults import GUARDRAIL_MODEL

PREFIX = "PERSONALIZATION_"


class ConfigError(ImproperlyConfigured):
    """Every problem found, one per line in the message and as a list in `problems`."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__(
            "Invalid personalization configuration:\n" + "\n".join(f"- {p}" for p in problems)
        )


def _tunable(default, low, high, doc: str, *, remote_ok: bool = True):
    return field(
        default=default, metadata={"low": low, "high": high, "doc": doc, "remote_ok": remote_ok}
    )


@dataclass(frozen=True, slots=True)
class PersonalizationConfig:
    # Model calls
    model: str = _tunable(GUARDRAIL_MODEL, None, None, "Model for the job, chat-to-edit and checks")
    model_timeout: float = _tunable(20.0, 1.0, 120.0, "Seconds per model call")
    job_deadline: float = _tunable(120.0, 10.0, 3570.0, "Seconds for all of one job's model calls")
    model_retries: int = _tunable(2, 0, 5, "Retries of a transient API error per call")
    lock_stale_seconds: int = _tunable(300, 60, 3600, "Age at which a held job lock is stale")
    update_max_tokens: int = _tunable(3000, 500, 8000, "max_tokens of the Profile update call")
    edit_max_tokens: int = _tunable(900, 200, 4000, "max_tokens of the chat-to-edit call")
    # What goes into the update
    max_prompts: int = _tunable(150, 10, 500, "Prompts per Profile update")
    max_prompt_chars: int = _tunable(1000, 100, 4000, "Characters kept per prompt")
    abandoned_turn_minutes: int = _tunable(
        15, 1, 120, "Minutes before an unanswered turn's prompt is read anyway"
    )
    # The Profile's shape
    profile_max_words: int = _tunable(150, 50, 400, "The Profile stays under this many words")
    profile_retry_words: int = _tunable(120, 20, 399, "Target words when a reply was too long")
    profile_max_dynamic: int = _tunable(4, 0, 8, "Dynamic (non-core) sections at most")
    # Text the user types. instructions_text is varchar(300): raising this needs a migration.
    max_instructions: int = _tunable(300, 50, 300, "Characters of Instructions")
    max_edit_request: int = _tunable(300, 50, 2000, "Characters of a chat-to-edit request")
    # Cost limits (0 refuses every run of that kind)
    job_per_hour: int = _tunable(10, 0, 1_000_000, "Profile jobs per user per hour")
    job_per_day: int = _tunable(300, 0, 1_000_000, "Profile jobs per day, whole site")
    nightly_per_day: int = _tunable(300, 0, 1_000_000, "Nightly runs per night, whole site")
    edit_per_hour: int = _tunable(10, 0, 1_000_000, "Chat-to-edit calls per user per hour")
    edit_per_day: int = _tunable(300, 0, 1_000_000, "Chat-to-edit calls per day, whole site")
    # The nightly run
    nightly_active_days: int = _tunable(30, 1, 365, "Never-run users must be active this recently")
    nightly_max_minutes: int = _tunable(240, 0, 1440, "Minutes one night may run (0: none)")
    # Process
    pool_workers: int = _tunable(
        2, 1, 16, "Background job threads per web process", remote_ok=False
    )
    recent_runs: int = _tunable(10, 1, 50, "Runs listed in the lab diagnostics")
    # The hidden plain comparison answer (`plain_shadow.py`), run after a personalized turn
    plain_shadow_rate: float = _tunable(
        1.0, 0.0, 1.0, "Share of personalized turns that get a hidden plain answer (0: off)"
    )
    plain_shadow_per_day: int = _tunable(
        3000, 0, 1_000_000, "Hidden plain answers per day, whole site"
    )
    plain_shadow_workers: int = _tunable(
        2, 1, 8, "Hidden plain answer threads per web process", remote_ok=False
    )
    plain_shadow_queue: int = _tunable(
        8, 0, 100, "Hidden plain answers waiting per web process; more are dropped", remote_ok=False
    )
    plain_shadow_timeout: float = _tunable(
        300.0, 30.0, 900.0, "Seconds one hidden plain answer may run"
    )

    def __post_init__(self) -> None:
        problems = _range_problems(self)
        if not any("expected" in p for p in problems):  # cross-field rules compare numbers
            problems += _cross_field_problems(self)
        if problems:
            raise ConfigError(problems)


def env_name(name: str) -> str:
    return PREFIX + name.upper()


# Every field with its variable name and whether a later remote source may set it.
ENV_FIELDS: dict[str, tuple[str, bool]] = {
    f.name: (env_name(f.name), f.metadata["remote_ok"]) for f in fields(PersonalizationConfig)
}

# Numbers the bundled prompt chapters state in words: (chapter, text, field). A test checks each
# text is in its chapter for the default value.
CHAPTER_NUMBERS: tuple[tuple[str, Callable[[PersonalizationConfig], str], str], ...] = (
    ("profile_update", lambda c: f"at most {c.max_prompts}, of any age", "max_prompts"),
    ("profile_update", lambda c: f"under {c.profile_max_words} words", "profile_max_words"),
    (
        "profile_update",
        lambda c: f"At most {number_word(c.profile_max_dynamic)} dynamic",
        "profile_max_dynamic",
    ),  # fmt: skip
    ("profile_alter", lambda c: f"at most {c.max_edit_request} characters", "max_edit_request"),
    ("profile_alter", lambda c: f"under {c.profile_max_words} words", "profile_max_words"),
    (
        "profile_alter",
        lambda c: f"at most {number_word(c.profile_max_dynamic)} such",
        "profile_max_dynamic",
    ),  # fmt: skip
)

_WORDS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight")


def number_word(n: int) -> str:
    return _WORDS[n] if 0 <= n < len(_WORDS) else str(n)


def _range_problems(cfg: PersonalizationConfig) -> list[str]:
    out = []
    for f in fields(cfg):
        value, low, high = getattr(cfg, f.name), f.metadata["low"], f.metadata["high"]
        label = env_name(f.name)
        kind = _KIND_OF[f.type] if isinstance(f.type, str) else f.type
        # bool is an int subclass but never a valid number here; an int is fine for a float field
        ok = isinstance(value, (int, float) if kind is float else kind) and not isinstance(
            value, bool
        )
        if not ok:
            out.append(f"{label}={value!r}: expected {_KIND_TEXT[kind]}")
        elif kind is str:
            if not value.strip() or value != value.strip():
                out.append(f"{label}: must be a non-empty value without surrounding spaces")
        elif not (low <= value <= high):
            out.append(f"{label}={value}: must be between {low} and {high}")
    return out


def _cross_field_problems(c: PersonalizationConfig) -> list[str]:
    out = []
    if c.job_deadline + 30 > c.lock_stale_seconds:
        out.append(
            f"PERSONALIZATION_JOB_DEADLINE={c.job_deadline:g} must be at least 30 below "
            f"PERSONALIZATION_LOCK_STALE_SECONDS={c.lock_stale_seconds}, or a slow job loses its lock"
        )
    if c.model_timeout > c.job_deadline:
        out.append(
            f"PERSONALIZATION_MODEL_TIMEOUT={c.model_timeout:g} must not exceed "
            f"PERSONALIZATION_JOB_DEADLINE={c.job_deadline:g}"
        )
    if c.profile_retry_words >= c.profile_max_words:
        out.append(
            f"PERSONALIZATION_PROFILE_RETRY_WORDS={c.profile_retry_words} must be below "
            f"PERSONALIZATION_PROFILE_MAX_WORDS={c.profile_max_words}"
        )
    if c.update_max_tokens < 10 * c.profile_max_words:
        out.append(
            f"PERSONALIZATION_UPDATE_MAX_TOKENS={c.update_max_tokens} must be at least 10 times "
            f"PERSONALIZATION_PROFILE_MAX_WORDS={c.profile_max_words}, or a full reply is cut off"
        )
    return out


_KIND_OF = {"int": int, "float": float, "str": str}
_KIND_TEXT = {int: "a whole number", float: "a number", str: "text"}


def _parse(kind: type, raw: str) -> Any:
    text = raw.strip()
    if kind is int:
        if not re.fullmatch(r"[+-]?[0-9]+", text):
            raise ValueError("not a whole number")
        return int(text)
    if kind is float:
        value = float(text)
        if not math.isfinite(value):
            raise ValueError("not a finite number")
        return value
    return text


def load(env: Mapping[str, str] | None = None) -> PersonalizationConfig:
    """Build the config from `env` (default: `os.environ`). Raises ConfigError (an
    ImproperlyConfigured) listing every variable that does not parse and every range and
    cross-field problem."""
    env = os.environ if env is None else env
    values: dict[str, Any] = {}
    problems = []
    for f in fields(PersonalizationConfig):
        name = ENV_FIELDS[f.name][0]
        raw = env.get(name, "")
        if not raw.strip():
            continue
        kind = _KIND_OF[f.type] if isinstance(f.type, str) else f.type
        try:
            values[f.name] = _parse(kind, raw)
        except ValueError:
            problems.append(f"{name}={raw!r}: expected {_KIND_TEXT[kind]}")
    try:
        cfg = PersonalizationConfig(**values)
    except ConfigError as exc:  # report range problems of the values that did parse, too
        problems += exc.problems
    if problems:
        raise ConfigError(problems)
    return cfg


def get() -> PersonalizationConfig:
    """The config in force. Read it at the point of use (not into a module constant), so a test's
    `settings.PERSONALIZATION` override, and later a remote refresh, take effect."""
    from django.conf import settings

    return settings.PERSONALIZATION
