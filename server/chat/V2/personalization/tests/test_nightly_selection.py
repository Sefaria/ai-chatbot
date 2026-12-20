"""Who the nightly update runs for, and the live triggers staying off. Fake model only."""

import io
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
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
    monkeypatch.setenv("PERSONALIZATION_NIGHTLY_ENABLED", "true")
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


def test_old_prompts_do_not_make_a_never_run_user_due(llm):
    add_prompt(USER, "an old question", at=ago(days=90))
    assert not due()


def test_recent_prompts_make_a_never_run_user_due(llm):
    add_prompt(USER, "a question", at=ago(days=3))
    assert due()


def test_the_active_window_is_configurable(llm, monkeypatch):
    monkeypatch.setenv("PERSONALIZATION_NIGHTLY_ACTIVE_DAYS", "2")
    add_prompt(USER, "a question", at=ago(days=3))
    assert not due()


def mark(user, at):
    store.set_enabled(user, "profile", True)
    store.mark_run(user, at)


def test_profile_runs_come_first_then_new_users_most_recent_first(llm):
    mark("run-new", ago(days=1))
    mark("run-old", ago(days=3))
    add_prompt("run-new", "later", at=ago(hours=1))
    add_prompt("run-old", "later", at=ago(hours=1))
    add_prompt("new-a", "a question", at=ago(days=5))
    same_time = ago(hours=2)  # equal activity: user id order decides
    add_prompt("new-b", "a question", at=same_time)
    add_prompt("new-c", "a question", at=same_time)
    add_prompt("anon:someone", "a question", at=ago(hours=1))
    order = store.nightly_candidates(timezone.now(), 30)
    # oldest run first; new users by activity, equal activity by user id; anon left out
    assert order == ["run-old", "run-new", "new-b", "new-c", "new-a"]


def test_dry_run_reports_the_order_and_runs_nothing(llm):
    add_prompt(USER, "a question", at=ago(hours=5))
    assert "dream dry run: 1 user(s) due of 1 candidate(s)" in command(
        "personalization_dream", "--dry-run"
    )
    assert llm.calls == []


def test_a_full_nightly_pool_stops_before_any_model_call(llm, monkeypatch):
    monkeypatch.setenv("PERSONALIZATION_NIGHTLY_PER_DAY", "0")
    add_prompt(USER, "a question", at=ago(hours=5))
    out = command("personalization_dream")
    assert "dream: 0 user(s) run (none)" in out and "stopped=pool" in out
    assert "due=0 unserved=1 not_screened=1" in out  # unserved counts candidates not reached
    assert llm.calls == []


def test_the_pool_running_out_mid_night_reports_the_rest_unserved(llm, monkeypatch):
    monkeypatch.setenv("PERSONALIZATION_NIGHTLY_PER_DAY", "1")
    add_prompt("first-user", "a question", at=ago(hours=5))
    add_prompt("second-user", "a question", at=ago(hours=5))
    out = command("personalization_dream")
    assert "dream: 1 user(s) run" in out and "stopped=pool" in out
    assert "due=1 unserved=1 not_screened=1" in out
    assert len(llm.calls) == 1


def test_the_time_budget_stops_the_night_before_any_user(llm, monkeypatch):
    monkeypatch.setenv("PERSONALIZATION_NIGHTLY_MAX_MINUTES", "0")
    add_prompt(USER, "a question", at=ago(hours=5))
    out = command("personalization_dream")
    assert "stopped=time" in out and "not_screened=1" in out
    assert llm.calls == []


def test_one_users_unexpected_error_does_not_end_the_night(llm, monkeypatch):
    real = profile_job.run_profile_job

    def boom_for_one(user_id, trigger, **kw):
        if user_id == "boom":
            raise RuntimeError("store down")
        return real(user_id, trigger, **kw)

    monkeypatch.setattr(profile_job, "run_profile_job", boom_for_one)
    add_prompt("boom", "a question", at=ago(hours=5))
    add_prompt(USER, "a question", at=ago(hours=5))
    out = command("personalization_dream")
    assert "exception=1" in out
    assert len(llm.calls) == 1


def test_the_command_fails_when_every_attempted_user_failed(llm, monkeypatch):
    def always_boom(user_id, trigger, **kw):
        raise RuntimeError("store down")

    monkeypatch.setattr(profile_job, "run_profile_job", always_boom)
    add_prompt(USER, "a question", at=ago(hours=5))
    with pytest.raises(CommandError):
        call_command("personalization_dream", stdout=io.StringIO(), stderr=io.StringIO())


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
    monkeypatch.setattr(
        runtime, "queue_job", lambda user_id, trigger, **kw: started.append(trigger)
    )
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
    monkeypatch.setattr(
        runtime, "queue_job", lambda user_id, trigger, **kw: started.append(trigger)
    )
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


# ---- Braintrust: one trace per night ------------------------------------------------------------


@pytest.fixture
def bt(monkeypatch):
    from chat.V2.personalization import tracing

    from .fake_braintrust import FakeLogger

    fake = FakeLogger()
    monkeypatch.setattr(tracing, "get_logger", lambda: fake)
    monkeypatch.setattr(tracing, "flush", lambda: None)
    return fake


def test_the_night_is_one_batch_span_with_a_span_per_run_and_a_summary(llm, bt, monkeypatch):
    from chat.management.commands import personalization_dream
    from chat.V2.personalization import tracing

    lines = []
    monkeypatch.setattr(
        personalization_dream.logger, "info", lambda msg, *args: lines.append(msg % args)
    )

    add_prompt("first-user", "a question", at=ago(hours=5))
    add_prompt("second-user", "a question", at=ago(hours=5))
    command("personalization_dream")
    batch = next(s for s in bt.spans if s.name == "personalization-nightly")
    runs = [s for s in bt.spans if s.name == "personalization-job"]
    assert batch.ended and len(runs) == 2 and all(s.ended for s in runs)
    assert {s.metadata["user"] for s in runs} == {
        tracing.user_hash("first-user"),
        tracing.user_hash("second-user"),
    }
    for span in runs:
        assert span.metadata["trigger"] == "nightly"
        assert span.metadata["status"] == "no_change" and span.metadata["run_id"]
        assert span.metadata["cost_usd"] is not None
    summary = batch.metadata["summary"]
    assert summary["served"] == 2 and summary["no_change"] == 2
    assert summary["failed"] == 0 and summary["over_limit"] == 0
    assert summary["cost_usd"] > 0
    assert len(lines) == 2  # batch start and end, not a line per user
    assert lines[0].startswith("personalization nightly start")
    assert "served=2" in lines[1] and "over_limit=0" in lines[1]
    assert "first-user" not in " ".join(lines)


def test_the_nightly_summary_counts_over_limit_and_failed(llm, bt, monkeypatch):
    real = profile_job.run_profile_job

    def boom_for_one(user_id, trigger, **kw):
        if user_id == "boom":
            raise RuntimeError("store down")
        return real(user_id, trigger, **kw)

    monkeypatch.setattr(profile_job, "run_profile_job", boom_for_one)
    add_prompt("boom", "a question", at=ago(hours=4))  # newer: its user comes first
    add_prompt(USER, "a question", at=ago(hours=5))
    # the pool has room for the check but the take fails: the run is refused as over the limit
    monkeypatch.setattr(profile_job.quota, "take_quotas", lambda scope, checks: False)
    command("personalization_dream")
    batch = next(s for s in bt.spans if s.name == "personalization-nightly")
    summary = batch.metadata["summary"]
    assert summary["failed"] == 1 and summary["over_limit"] == 1 and summary["served"] == 0
    statuses = sorted(
        s.metadata.get("status", "") for s in bt.spans if s.name == "personalization-job"
    )
    assert statuses == ["error", "over_limit"]
    assert ProfileWriterRun.objects.filter(status="over_limit").count() == 1


@pytest.mark.parametrize("value", ["", "false", "0", "yes"])
def test_the_nightly_run_is_off_unless_switched_on(llm, monkeypatch, value):
    add_prompt(USER, "What does Rashi say on Genesis 1:1?", at=ago(hours=5))
    monkeypatch.setenv("PERSONALIZATION_NIGHTLY_ENABLED", value)
    assert "dream skipped: the nightly run is switched off" in command("personalization_dream")
    assert llm.calls == []
    assert not ProfileWriterRun.objects.exists()


def test_the_nightly_run_works_when_switched_on(llm, monkeypatch):
    add_prompt(USER, "What does Rashi say on Genesis 1:1?", at=ago(hours=5))
    monkeypatch.setenv("PERSONALIZATION_NIGHTLY_ENABLED", "TRUE")
    command("personalization_dream")
    assert len(llm.calls) == 1
