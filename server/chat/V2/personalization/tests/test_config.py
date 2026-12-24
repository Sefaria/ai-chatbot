"""The tunables: parsing, validation, and the numbers the prompt chapters state in words."""

import dataclasses
from pathlib import Path

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from chat.V2.personalization import config
from chat.V2.personalization.config import ConfigError, PersonalizationConfig, load
from chat.V2.prompts.chapters import _bundled

README = Path(config.__file__).with_name("README.md")


def problems(env):
    with pytest.raises(ConfigError) as caught:
        load(env)
    return caught.value.problems


DEFAULTS = {
    "model": "claude-haiku-4-5-20251001",
    "model_timeout": 20.0,
    "job_deadline": 120.0,
    "model_retries": 2,
    "lock_stale_seconds": 300,
    "update_max_tokens": 3000,
    "edit_max_tokens": 900,
    "max_prompts": 150,
    "max_prompt_chars": 1000,
    "abandoned_turn_minutes": 15,
    "profile_max_words": 150,
    "profile_retry_words": 120,
    "profile_max_dynamic": 4,
    "max_instructions": 300,
    "max_edit_request": 300,
    "job_per_hour": 10,
    "job_per_day": 300,
    "nightly_per_day": 300,
    "edit_per_hour": 10,
    "edit_per_day": 300,
    "nightly_active_days": 30,
    "nightly_max_minutes": 240,
    "pool_workers": 2,
    "recent_runs": 10,
    "plain_shadow_rate": 1.0,
    "plain_shadow_per_day": 3000,
    "plain_shadow_workers": 2,
    "plain_shadow_queue": 8,
    "plain_shadow_timeout": 300.0,
}


def test_no_variables_gives_todays_values():
    cfg = load({})
    assert cfg == PersonalizationConfig()
    assert dataclasses.asdict(cfg) == DEFAULTS


def test_a_whitespace_only_variable_means_default():
    assert load({"PERSONALIZATION_MAX_PROMPTS": "  ", "PERSONALIZATION_MODEL": "\t"}) == load({})


def test_settings_holds_the_loaded_config():
    assert isinstance(settings.PERSONALIZATION, PersonalizationConfig)
    assert config.get() is settings.PERSONALIZATION


def test_values_are_read_and_empty_means_default():
    cfg = load(
        {
            "PERSONALIZATION_JOB_PER_HOUR": " 0 ",
            "PERSONALIZATION_MODEL_TIMEOUT": "7.5",
            "PERSONALIZATION_MODEL": "claude-haiku-5-5",
            "PERSONALIZATION_MAX_PROMPTS": "",
            "UNRELATED": "x",
        }
    )
    assert (cfg.job_per_hour, cfg.model_timeout, cfg.model) == (0, 7.5, "claude-haiku-5-5")
    assert cfg.max_prompts == 150


@pytest.mark.parametrize(
    "name,raw",
    [
        ("PERSONALIZATION_MAX_PROMPTS", "12.0"),
        ("PERSONALIZATION_MAX_PROMPTS", "ten"),
        ("PERSONALIZATION_POOL_WORKERS", "2e0"),
        ("PERSONALIZATION_MODEL_TIMEOUT", "nan"),
        ("PERSONALIZATION_MODEL_TIMEOUT", "inf"),
        ("PERSONALIZATION_MODEL_TIMEOUT", "fast"),
        ("PERSONALIZATION_MAX_PROMPTS", "١٢٠"),  # non-ASCII digits
        ("PERSONALIZATION_MAX_PROMPTS", "--5"),
        ("PERSONALIZATION_MAX_PROMPTS", "1_0"),
    ],
)
def test_a_value_that_does_not_parse_is_refused(name, raw):
    [problem] = problems({name: raw})
    assert problem.startswith(f"{name}={raw!r}: expected")


@pytest.mark.parametrize(
    "name,raw",
    [
        ("PERSONALIZATION_JOB_PER_HOUR", "-1"),
        ("PERSONALIZATION_MODEL_RETRIES", "6"),
        ("PERSONALIZATION_POOL_WORKERS", "0"),
        ("PERSONALIZATION_MAX_INSTRUCTIONS", "301"),  # the column is varchar(300)
        ("PERSONALIZATION_MODEL_TIMEOUT", "0.5"),
    ],
)
def test_a_value_out_of_range_is_refused(name, raw):
    [problem] = problems({name: raw})
    assert problem.startswith(f"{name}=") and "must be between" in problem


def test_the_job_deadline_stays_30_seconds_under_the_lock_stale_time():
    assert load({"PERSONALIZATION_JOB_DEADLINE": "270"}).job_deadline == 270
    [problem] = problems({"PERSONALIZATION_JOB_DEADLINE": "271"})
    assert "PERSONALIZATION_LOCK_STALE_SECONDS=300" in problem
    cfg = load({"PERSONALIZATION_JOB_DEADLINE": "600", "PERSONALIZATION_LOCK_STALE_SECONDS": "900"})
    assert (cfg.job_deadline, cfg.lock_stale_seconds) == (600, 900)


def test_other_cross_field_rules():
    assert "RETRY_WORDS=150 must be below" in problems({"PERSONALIZATION_PROFILE_RETRY_WORDS": "150"})[0]  # fmt: skip
    assert (
        "MODEL_TIMEOUT=100 must not exceed"
        in problems({"PERSONALIZATION_MODEL_TIMEOUT": "100", "PERSONALIZATION_JOB_DEADLINE": "90"})[
            0
        ]
    )
    assert (
        "UPDATE_MAX_TOKENS=1000 must be at least 10 times"
        in problems({"PERSONALIZATION_UPDATE_MAX_TOKENS": "1000"})[0]
    )


def test_every_problem_is_listed_at_once():
    found = problems(
        {
            "PERSONALIZATION_MAX_PROMPTS": "many",
            "PERSONALIZATION_POOL_WORKERS": "99",
            "PERSONALIZATION_JOB_DEADLINE": "290",
        }
    )
    assert len(found) == 3
    with pytest.raises(ImproperlyConfigured, match="MAX_PROMPTS.*\n.*POOL_WORKERS.*\n.*DEADLINE"):
        load({"PERSONALIZATION_MAX_PROMPTS": "many", "PERSONALIZATION_POOL_WORKERS": "99", "PERSONALIZATION_JOB_DEADLINE": "290"})  # fmt: skip


def test_an_explicit_plus_sign_is_a_whole_number():
    assert load({"PERSONALIZATION_MAX_PROMPTS": "+20"}).max_prompts == 20


@pytest.mark.parametrize(
    "overrides",
    [{"pool_workers": True}, {"model": 123}, {"model_timeout": "20"}, {"max_prompts": 20.5}],
)
def test_a_wrong_type_is_a_config_error_not_a_type_error(overrides):
    with pytest.raises(ConfigError):
        PersonalizationConfig(**overrides)


def test_an_int_is_fine_for_a_float_field():
    assert PersonalizationConfig(model_timeout=30).model_timeout == 30


def test_a_blank_model_is_refused():
    with pytest.raises(ConfigError):
        PersonalizationConfig(model=" ")


def test_the_object_is_frozen_and_replace_validates():
    cfg = load({})
    with pytest.raises(dataclasses.FrozenInstanceError):
        cfg.max_prompts = 1
    with pytest.raises(ConfigError):
        dataclasses.replace(cfg, profile_max_words=100)  # retry words 120 is no longer below


def test_only_the_pool_sizes_are_kept_from_a_later_remote_source():
    assert [name for name, (_, remote_ok) in config.ENV_FIELDS.items() if not remote_ok] == [
        "pool_workers",
        "plain_shadow_workers",
        "plain_shadow_queue",
    ]


@pytest.mark.parametrize(
    "env,problem",
    [
        ({"PERSONALIZATION_PLAIN_SHADOW_RATE": "1.5"}, "PERSONALIZATION_PLAIN_SHADOW_RATE=1.5"),
        ({"PERSONALIZATION_PLAIN_SHADOW_RATE": "-0.1"}, "PERSONALIZATION_PLAIN_SHADOW_RATE=-0.1"),
        ({"PERSONALIZATION_PLAIN_SHADOW_RATE": "half"}, "PERSONALIZATION_PLAIN_SHADOW_RATE='half'"),
        ({"PERSONALIZATION_PLAIN_SHADOW_WORKERS": "0"}, "PERSONALIZATION_PLAIN_SHADOW_WORKERS=0"),
        ({"PERSONALIZATION_PLAIN_SHADOW_PER_DAY": "-1"}, "PERSONALIZATION_PLAIN_SHADOW_PER_DAY=-1"),
    ],
)
def test_plain_shadow_values_out_of_range_stop_startup(env, problem):
    with pytest.raises(ConfigError) as caught:
        load(env)
    assert any(p.startswith(problem) for p in caught.value.problems)


def test_plain_shadow_rate_zero_and_fractions_are_read():
    assert load({"PERSONALIZATION_PLAIN_SHADOW_RATE": "0"}).plain_shadow_rate == 0.0
    assert load({"PERSONALIZATION_PLAIN_SHADOW_RATE": "0.25"}).plain_shadow_rate == 0.25


@pytest.mark.parametrize("chapter,text,field", config.CHAPTER_NUMBERS)
def test_the_bundled_chapters_state_the_default_numbers(chapter, text, field):
    """A chapter states a limit in words; changing that default means editing the chapter (and its
    Braintrust copy) too."""
    assert text(PersonalizationConfig()) in _bundled(chapter), (chapter, field)


def test_the_readme_lists_every_variable():
    readme = README.read_text(encoding="utf-8")
    missing = [env for env, _ in config.ENV_FIELDS.values() if f"`{env}`" not in readme]
    assert missing == []
