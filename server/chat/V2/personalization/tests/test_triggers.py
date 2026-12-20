"""Triggers: the session-end sweep, the dream command's selection, job health. Fake model only; the commands go through `call_command`."""

import io
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from chat.models import ChatMessage, ProfileWriterRun
from chat.tests.test_streaming_integration import create_test_token
from chat.V2 import views
from chat.V2.agent import AgentResponse
from chat.V2.personalization import health, profile_job, quota, runtime
from chat.V2.personalization import profile_store as store
from chat.V2.personalization.llm import FakeLLMClient

from .test_profile_store import add_prompt

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def env(monkeypatch, settings):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key-not-real")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("PERSONALIZATION_OVERRIDE_ALLOW_ALL", "true")
    monkeypatch.setenv("PERSONALIZATION_NIGHTLY_ENABLED", "true")
    settings.PERSONALIZATION_OVERRIDE_ENABLED = True
    settings.PERSONALIZATION_JEV_GATE = "off"
    settings.PERSONALIZATION_LIVE_TRIGGERS = True  # these tests cover the live triggers
    monkeypatch.setenv("PERSONALIZATION_LAB_SEED", "true")  # the every-message switch is a lab tool


@pytest.fixture
def llm(monkeypatch):
    """One fake model for the whole test; the job builds its client from `AnthropicLLMClient`."""

    def respond(system, user):
        if "yes or no" in system:
            return "no"
        return json.dumps(
            {
                "sections": [
                    {
                        "key": "answer_style",
                        "heading": "",
                        "body": "You like short answers.",
                        "origin": "inferred",
                        "support": [1],
                    }
                ]
            }
        )

    fake = FakeLLMClient(respond)
    monkeypatch.setattr(profile_job, "AnthropicLLMClient", lambda: fake)
    return fake


def ago(minutes):
    return timezone.now() - timedelta(minutes=minutes)


def say(user, text, minutes, session="s1"):
    add_prompt(user, text, session=session, at=ago(minutes))


def command(name, *args):
    out = io.StringIO()
    call_command(name, *args, stdout=out)
    return out.getvalue()


def runs(window="session"):
    return ProfileWriterRun.objects.filter(window=window).count()


# ---- sweep -------------------------------------------------------------------------------------


def test_sweep_runs_users_idle_for_31_minutes_and_not_29(llm):
    say("idle-user", "a question", 31)
    say("busy-user", "a question", 29)
    command("personalization_sweep")
    assert runs() == 1
    assert ProfileWriterRun.objects.get().user_id == "idle-user"
    assert store.get_sections("idle-user") and not store.get_sections("busy-user")


def test_the_newest_prompt_decides_not_the_oldest(llm):
    say("u", "an old question", 90)
    say("u", "a fresh question", 5)
    command("personalization_sweep")
    assert runs() == 0


def test_sweep_dry_run_runs_nothing(llm):
    say("u", "a question", 40)
    assert "1 user(s) due" in command("personalization_sweep", "--dry-run")
    assert runs() == 0 and llm.calls == []


def test_sweep_skips_anonymous_ids_and_a_gate_that_is_off(llm, settings):
    say("anon:abc", "a question", 40)
    command("personalization_sweep")
    assert runs() == 0
    say("u", "a question", 40)
    settings.PERSONALIZATION_OVERRIDE_ENABLED = False
    command("personalization_sweep")
    assert runs() == 0


def test_sweep_ignores_hidden_sessions(llm):
    from chat.models import ChatSession

    say("u", "a hidden question", 40, session="hid")
    ChatSession.objects.create(session_id="hid", user_id="u", is_deleted=True)
    command("personalization_sweep")
    assert runs() == 0


def test_sweep_skips_a_user_who_is_already_running(llm):
    say("u", "a question", 40)
    assert quota.acquire_job_lock("u", timezone.now())
    command("personalization_sweep")
    assert runs() == 0


# ---- dream command -----------------------------------------------------------------------------


def test_dream_dry_run_runs_nothing(llm):
    say("u", "a question", 600)
    assert "dream dry run: 1 user(s) due" in command("personalization_dream", "--dry-run")
    assert ProfileWriterRun.objects.count() == 0 and llm.calls == []


# ---- health ------------------------------------------------------------------------------------


def by_name(snapshot):
    return {j["name"]: j for j in snapshot["jobs"]}


def test_health_is_empty_before_any_run():
    jobs = by_name(health.snapshot())
    assert set(jobs) == {"session"}
    assert jobs["session"] == {"name": "session", "lastRunAt": None, "lastWriteAt": None}


def test_a_run_that_wrote_sets_last_write_and_a_no_change_run_moves_only_last_run(llm):
    say("u", "a question", 40)
    assert profile_job.run_profile_job("u", "idle", llm=llm).status == "applied"
    first = by_name(health.snapshot())["session"]
    assert first["lastRunAt"] and first["lastWriteAt"] == first["lastRunAt"]
    # Nothing new: a no_change run.
    assert profile_job.run_profile_job("u", "idle", llm=llm).status == "no_change"
    second = by_name(health.snapshot())["session"]
    assert (
        second["lastRunAt"] >= first["lastRunAt"] and second["lastWriteAt"] == first["lastWriteAt"]
    )
    assert ProfileWriterRun.objects.filter(status="no_change").count() == 1


# ---- after-reply trigger -----------------------------------------------------------------------

SECRET = "test-secret-key-for-tokens"
USER = "user_123"


@pytest.fixture(name="queued")
def queued_calls(monkeypatch):
    """Replace the pool with a recorder, and stub the model and the services around the stream."""
    calls = []
    monkeypatch.setattr(
        runtime, "queue_job", lambda user_id, trigger, **kw: calls.append((user_id, trigger))
    )
    executors = []

    def executor_factory():
        executor = ThreadPoolExecutor(max_workers=1)
        executors.append(executor)
        return executor

    with (
        patch("chat.V2.views._create_traced_executor", side_effect=executor_factory),
        patch("chat.V2.views._flush_braintrust"),
        patch("chat.V2.views.get_summary_service") as summary,
        patch("chat.V2.appetizer.appetizer_service.get_appetizer_service") as appetizer,
        patch("chat.V2.views.get_agent_service") as get_agent,
    ):
        summary.return_value.update_summary.return_value.to_prompt_text.return_value = "summary"
        appetizer.return_value.find_appetizer = AsyncMock(return_value=None)
        agent = MagicMock()
        agent.send_message = AsyncMock(
            return_value=AgentResponse(
                content="An answer.", tool_calls=[], latency_ms=10, trace_id="trace_1"
            )
        )
        get_agent.return_value = agent
        yield calls
        for executor in executors:
            executor.shutdown(wait=True)


def send(session, message, *, user=USER, context=None):
    body = {
        "userId": create_test_token(user, SECRET) if user else "anon-abc",
        "sessionId": session,
        "messageId": message,
        "timestamp": timezone.now().isoformat(),
        "text": "A made-up question.",
    }
    if context:
        body["context"] = context
    with override_settings(CHATBOT_USER_TOKEN_SECRET=SECRET):
        response = APIClient().post("/api/v2/chat/stream", data=body, format="json")
    assert response.status_code == 200
    return b"".join(response.streaming_content).decode()


def test_the_first_message_of_a_new_session_queues_one_job_and_later_ones_none(queued):
    store.set_testing(USER, update_every_message=False)
    send("sess-1", "m1")
    assert queued == [(USER, "new_chat")]
    send("sess-1", "m2")
    send("sess-1", "m3")
    assert queued == [(USER, "new_chat")]
    send("sess-2", "m4")
    assert queued == [(USER, "new_chat"), (USER, "new_chat")]


def test_every_message_switch_queues_one_job_per_reply(queued):
    store.set_testing(USER, update_every_message=True)
    send("sess-1", "m1")
    send("sess-1", "m2")
    send("sess-1", "m3")
    assert queued == [(USER, "every_message")] * 3


def test_the_plain_arm_queues_nothing(queued):
    store.set_testing(USER, update_every_message=True)
    send("sess-1", "m1", context={"personalizationMode": "off"})
    assert queued == []


def test_a_closed_gate_queues_nothing(queued, settings):
    settings.PERSONALIZATION_OVERRIDE_ENABLED = False
    send("sess-1", "m1")
    assert queued == []


def test_an_anonymous_user_queues_nothing(queued):
    assert (
        views._queue_personalization_job(
            SimpleNamespace(is_anonymous=True),
            "anon:abc",
            plain=False,
            first_in_session=True,
            response_message=SimpleNamespace(status=ChatMessage.Status.SUCCESS),
        )
        is None
    )
    assert queued == []


def test_a_refused_or_failed_turn_queues_nothing(queued):
    for status in (ChatMessage.Status.REFUSED, ChatMessage.Status.FAILED):
        views._queue_personalization_job(
            SimpleNamespace(is_anonymous=False),
            USER,
            plain=False,
            first_in_session=True,
            response_message=SimpleNamespace(status=status),
        )
    assert queued == []


def test_a_queueing_error_does_not_break_the_reply(queued, monkeypatch):
    def boom(user_id, trigger, **kw):
        raise RuntimeError("pool is gone")

    monkeypatch.setattr(runtime, "queue_job", boom)
    assert "event: message" in send("sess-1", "m1")


# ---- the background pool -----------------------------------------------------------------------


def test_queue_job_runs_the_job_in_the_background_and_in_order_per_user(monkeypatch):
    seen = []
    monkeypatch.setattr(
        profile_job, "run_profile_job", lambda user_id, trigger: seen.append((user_id, trigger))
    )
    for n in range(5):
        runtime.queue_job("u", f"t{n}")
    assert runtime.wait_for_idle()
    assert seen == [("u", f"t{n}") for n in range(5)]


def test_a_job_exception_is_swallowed_and_the_pool_keeps_working(monkeypatch):
    seen = []

    def run(user_id, trigger):
        if trigger == "boom":
            raise RuntimeError("model down")
        seen.append(trigger)

    monkeypatch.setattr(profile_job, "run_profile_job", run)
    runtime.queue_job("u", "boom")
    runtime.queue_job("u", "fine")
    assert runtime.wait_for_idle()
    assert seen == ["fine"]


def test_queue_job_closes_database_connections_after_each_job(monkeypatch):
    closed = []
    monkeypatch.setattr(profile_job, "run_profile_job", lambda user_id, trigger: None)
    monkeypatch.setattr("django.db.connections.close_all", lambda: closed.append(1))
    runtime.queue_job("u", "t")
    assert runtime.wait_for_idle() and closed == [1]


# ---- coalescing: one waiting job per trigger per user ------------------------------------------


@pytest.fixture
def blocked_job(monkeypatch):
    """A first job that holds the user's worker until the test lets it finish. Later runs record."""
    seen, started, release = [], threading.Event(), threading.Event()

    def run(user_id, trigger):
        seen.append(trigger)
        if trigger == "running":
            started.set()
            release.wait(5)

    monkeypatch.setattr(profile_job, "run_profile_job", run)
    yield seen, started, release
    release.set()


def test_a_second_every_message_while_one_waits_adds_no_job(blocked_job):
    seen, started, release = blocked_job
    runtime.queue_job("u-coalesce", "running")
    assert started.wait(5)
    for _ in range(3):
        runtime.queue_job("u-coalesce", "every_message")
    release.set()
    assert runtime.wait_for_idle()
    assert seen == ["running", "every_message"]


def test_the_running_job_does_not_absorb_the_next_trigger(blocked_job):
    seen, started, release = blocked_job
    runtime.queue_job("u-running", "running")
    assert started.wait(5)
    runtime.queue_job("u-running", "every_message")  # the running one is not in the queue
    release.set()
    assert runtime.wait_for_idle()
    assert seen == ["running", "every_message"]


def test_different_triggers_are_not_coalesced(blocked_job):
    seen, started, release = blocked_job
    runtime.queue_job("u-kinds", "running")
    assert started.wait(5)
    runtime.queue_job("u-kinds", "every_message")
    runtime.queue_job("u-kinds", "new_chat")
    release.set()
    assert runtime.wait_for_idle()
    assert seen == ["running", "every_message", "new_chat"]


def test_coalescing_keeps_the_pending_count_right(blocked_job):
    seen, started, release = blocked_job
    runtime.queue_job("u-count", "running")
    assert started.wait(5)
    for _ in range(4):
        runtime.queue_job("u-count", "every_message")
    with runtime._idle:
        assert runtime._pending == 2  # the running job and the one waiting
    release.set()
    assert runtime.wait_for_idle()
    with runtime._idle:
        assert runtime._pending == 0
    assert seen == ["running", "every_message"]


def test_another_user_is_not_coalesced_with(blocked_job):
    seen, started, release = blocked_job
    runtime.queue_job("u-first", "running")
    assert started.wait(5)
    runtime.queue_job("u-first", "every_message")
    runtime.queue_job("u-second", "every_message")
    release.set()
    assert runtime.wait_for_idle()
    assert sorted(seen) == ["every_message", "every_message", "running"]


# ---- tracing: the job span and the turn that triggered it ---------------------------------------


def test_a_job_span_carries_the_hashed_user_status_and_cost_and_the_turn_gets_the_result(
    monkeypatch,
):
    from chat.V2.personalization import tracing

    from .fake_braintrust import FakeLogger

    fake = FakeLogger()
    monkeypatch.setattr(tracing, "get_logger", lambda: fake)
    monkeypatch.setattr(
        profile_job,
        "run_profile_job",
        lambda user_id, trigger: profile_job.RunResult("applied", None, 7, 0.0123),
    )
    runtime.queue_job("traced-user", "every_message", trace_id="turn-trace-1")
    assert runtime.wait_for_idle()
    [span] = fake.spans
    assert span.name == "personalization-job" and span.ended
    assert span.metadata["trigger"] == "every_message"
    assert span.metadata["user"] == tracing.user_hash("traced-user") != "traced-user"
    assert span.metadata["status"] == "applied" and span.metadata["cost_usd"] == 0.0123
    assert fake.updates == [
        {
            "id": "turn-trace-1",
            "metadata": {
                "profile_update": {
                    "run_id": 7,
                    "status": "applied",
                    "reason": None,
                    "cost_usd": 0.0123,
                }
            },
        }
    ]


def test_an_over_limit_job_is_traced_as_over_limit(monkeypatch):
    from chat.V2.personalization import tracing

    from .fake_braintrust import FakeLogger

    fake = FakeLogger()
    monkeypatch.setattr(tracing, "get_logger", lambda: fake)
    monkeypatch.setattr(
        profile_job,
        "run_profile_job",
        lambda user_id, trigger: profile_job.RunResult("quota", "over_limit", 3),
    )
    runtime.queue_job("u-limit", "every_message")
    assert runtime.wait_for_idle()
    assert fake.spans[0].metadata["status"] == "over_limit"
    assert fake.updates == []  # no turn trace to update


def test_the_reply_passes_its_trace_id_to_the_job(queued, monkeypatch):
    seen = []
    monkeypatch.setattr(
        runtime, "queue_job", lambda user_id, trigger, **kw: seen.append((trigger, kw))
    )
    store.set_testing(USER, update_every_message=True)
    send("sess-1", "m1")
    assert seen == [("every_message", {"trace_id": "trace_1"})]
