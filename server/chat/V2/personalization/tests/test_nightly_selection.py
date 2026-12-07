"""Who the nightly update runs for, and the live triggers staying off. Fake model only."""

import io
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from django.utils import timezone

from chat.models import ProfileWriterRun
from chat.V2 import views
from chat.V2.personalization import profile_job, runtime
from chat.V2.personalization import profile_store as store
from chat.V2.personalization.llm import FakeLLMClient

from .test_profile_store import add_prompt

pytestmark = pytest.mark.django_db

USER = "night-user"


@pytest.fixture(autouse=True)
def env(monkeypatch, settings):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("PERSONALIZATION_OVERRIDE_ALLOW_ALL", "true")
    settings.PERSONALIZATION_OVERRIDE_ENABLED = True
    settings.PERSONALIZATION_JEV_GATE = "off"


@pytest.fixture
def llm(monkeypatch):
    def respond(system, user):
        if "yes or no" in system:
            return "no"
        return json.dumps({"sections": []})

    fake = FakeLLMClient(respond)
    monkeypatch.setattr(profile_job, "AnthropicLLMClient", lambda: fake)
    return fake


def ago(**kw):
    return timezone.now() - timedelta(**kw)


def command(name, *args):
    out = io.StringIO()
    call_command(name, *args, stdout=out)
    return out.getvalue()


def due():
    return "dream dry run: 1 user(s) due" in command("personalization_dream", "--dry-run")


def test_never_run_user_with_prompts_is_due_and_not_after_a_run(llm):
    add_prompt(USER, "a question", at=ago(hours=5))
    assert due()
    assert "dream: 1 user(s) run" in command("personalization_dream")
    assert store.get_settings(USER).last_run_at is not None
    assert not due()


def test_second_invocation_the_same_night_finds_nobody(llm):
    add_prompt(USER, "a question", at=ago(hours=5))
    command("personalization_dream")
    assert "dream: 0 user(s) run (none)" in command("personalization_dream")
    assert llm.calls and len(llm.calls) == 1


def test_a_new_prompt_after_the_last_run_makes_the_user_due(llm):
    add_prompt(USER, "a question", at=ago(hours=5))
    command("personalization_dream")
    add_prompt(USER, "another question", at=timezone.now() + timedelta(seconds=1))
    assert due()


@pytest.mark.parametrize("change", ["text", "toggle"])
def test_an_instructions_change_after_the_last_run_makes_the_user_due(llm, change):
    add_prompt(USER, "a question", at=ago(hours=5))
    command("personalization_dream")
    assert not due()
    if change == "text":
        store.set_instructions(USER, "Be brief.")
    else:
        store.set_enabled(USER, "instructions", False)
    assert due()
    command("personalization_dream")
    assert not due()


def test_instructions_alone_make_a_never_run_user_due(llm):
    store.set_instructions(USER, "Be brief.")
    assert due()


def test_disabled_users_are_not_due(llm, settings):
    add_prompt(USER, "a question", at=ago(hours=5))
    add_prompt("anon:x", "a question", at=ago(hours=5))
    store.set_enabled(USER, "profile", False)
    assert not due()
    store.set_enabled(USER, "profile", True)
    settings.PERSONALIZATION_OVERRIDE_ENABLED = False
    assert not due()


def test_old_prompts_still_make_a_never_run_user_due(llm):
    add_prompt(USER, "an old question", at=ago(days=90))
    assert due()


def test_run_now_runs_the_job_whether_or_not_the_user_is_due(llm):
    command("personalization_dream")  # nothing is due
    result = profile_job.run_profile_job(USER, "run_now")
    assert result.status == "no_change"


# ---- live triggers -----------------------------------------------------------------------------


def test_sweep_is_a_no_op_while_live_triggers_are_off(llm, settings):
    settings.PERSONALIZATION_LIVE_TRIGGERS = False
    add_prompt(USER, "a question", at=ago(hours=5))
    assert "live triggers off" in command("personalization_sweep")
    assert ProfileWriterRun.objects.count() == 0 and llm.calls == []


@pytest.mark.parametrize("switch", [False, True])
@pytest.mark.parametrize("first_in_session", [True, False])
@pytest.mark.parametrize("live", [False, True])
def test_which_trigger_a_reply_queues(monkeypatch, settings, first_in_session, live, switch):
    """The tester's every-message switch works with live triggers off; new_chat needs them on."""
    from types import SimpleNamespace

    from chat.models import ChatMessage

    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("PERSONALIZATION_LAB_SEED", "true")
    settings.PERSONALIZATION_LIVE_TRIGGERS = live
    store.set_testing(USER, update_every_message=switch)
    started = []
    monkeypatch.setattr(runtime, "_get_pool", lambda: pytest.fail("a job was queued"))
    monkeypatch.setattr(runtime, "queue_job", lambda user_id, trigger: started.append(trigger))
    views._queue_personalization_job(
        SimpleNamespace(is_anonymous=False),
        USER,
        plain=False,
        first_in_session=first_in_session,
        response_message=SimpleNamespace(status=ChatMessage.Status.SUCCESS),
    )
    if switch:
        expected = ["every_message"]
    elif first_in_session and live:
        expected = ["new_chat"]
    else:
        expected = []
    assert started == expected


def test_outside_a_lab_deployment_the_hidden_switch_queues_nothing(monkeypatch, settings):
    """The switch defaults on, but its testing tools show only on lab deployments; elsewhere it must do nothing."""
    from chat.models import ChatMessage

    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.delenv("PERSONALIZATION_LAB_SEED", raising=False)
    monkeypatch.setattr(views.personalization_gate, "enabled_for", lambda user_id: True)
    settings.PERSONALIZATION_LIVE_TRIGGERS = False
    started = []
    monkeypatch.setattr(runtime, "queue_job", lambda user_id, trigger: started.append(trigger))
    for first in (True, False):
        views._queue_personalization_job(
            SimpleNamespace(is_anonymous=False),
            USER,
            plain=False,
            first_in_session=first,
            response_message=SimpleNamespace(status=ChatMessage.Status.SUCCESS),
        )
    assert started == []


def test_queue_job_itself_drops_live_triggers_while_off(monkeypatch, settings):
    settings.PERSONALIZATION_LIVE_TRIGGERS = False
    monkeypatch.setattr(runtime, "_get_pool", lambda: pytest.fail("a job was queued"))
    runtime.queue_job(USER, "new_chat")


def test_queue_job_takes_the_every_message_switch_while_off(monkeypatch, settings):
    settings.PERSONALIZATION_LIVE_TRIGGERS = False
    submitted = []
    pending_before = runtime._pending
    monkeypatch.setattr(
        runtime, "_get_pool", lambda: SimpleNamespace(submit=lambda fn, uid: submitted.append(uid))
    )
    try:
        runtime.queue_job(USER, "every_message")
        assert submitted == [USER]
    finally:
        runtime._user_queues.pop(USER, None)
        with runtime._idle:
            runtime._pending = pending_before


def test_the_seed_helper_writes_prompts_the_update_reads(llm):
    from .support.seed_live_user import seed

    assert seed() == 12
    prompts = store.unprocessed_user_prompts("live-check-user", None)
    assert len(prompts) == 12
    assert prompts[-1].server_timestamp < timezone.now() - timedelta(hours=1)
    assert due()
