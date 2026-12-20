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


def test_no_variables_gives_todays_values():
    cfg = load({})
    assert cfg == PersonalizationConfig()
    assert (cfg.model_timeout, cfg.job_deadline, cfg.model_retries) == (20.0, 120.0, 2)
    assert (cfg.max_prompts, cfg.profile_max_words, cfg.profile_max_dynamic) == (150, 150, 4)
    assert (cfg.job_per_hour, cfg.job_per_day, cfg.nightly_per_day) == (10, 300, 300)
    assert (cfg.lock_stale_seconds, cfg.max_instructions, cfg.pool_workers) == (300, 300, 2)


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


def test_a_blank_model_is_refused():
    with pytest.raises(ConfigError):
        PersonalizationConfig(model=" ")


def test_the_object_is_frozen_and_replace_validates():
    cfg = load({})
    with pytest.raises(dataclasses.FrozenInstanceError):
        cfg.max_prompts = 1
    with pytest.raises(ConfigError):
        dataclasses.replace(cfg, profile_max_words=100)  # retry words 120 is no longer below


def test_only_pool_workers_is_kept_from_a_later_remote_source():
    assert [name for name, (_, remote_ok) in config.ENV_FIELDS.items() if not remote_ok] == [
        "pool_workers"
    ]


@pytest.mark.parametrize("chapter,text,field", config.CHAPTER_NUMBERS)
def test_the_bundled_chapters_state_the_default_numbers(chapter, text, field):
    """A chapter states a limit in words; changing that default means editing the chapter (and its
    Braintrust copy) too."""
    assert text(PersonalizationConfig()) in _bundled(chapter), (chapter, field)


def test_the_readme_lists_every_variable():
    readme = README.read_text(encoding="utf-8")
    missing = [env for env, _ in config.ENV_FIELDS.values() if f"`{env}`" not in readme]
    assert missing == []
