"""The hidden plain comparison answer: when it is scheduled, its limits, and what it leaves behind
(a Braintrust trace linked to the turn, nothing in the database). Fake agent and fake Braintrust."""

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from django.test import RequestFactory, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from chat.models import ChatMessage, LabQuota
from chat.sefaria_base_url import SefariaBaseUrlMiddleware, request_sefaria_base_url
from chat.tests.test_streaming_integration import create_test_token
from chat.V2.agent import AgentResponse, MessageContext
from chat.V2.agent.tool_executor import SefariaToolExecutor
from chat.V2.agent.trace_logger import BraintrustTraceLogger
from chat.V2.agent.tracing_guard import suppress_tracing
from chat.V2.personalization import plain_shadow, tracing
from chat.V2.personalization import profile_store as store
from chat.V2.pricing import get_cost_accumulator

from .fake_braintrust import FakeLogger

pytestmark = pytest.mark.django_db(transaction=True)

SECRET = "test-secret-key-for-tokens"
USER = "user_123"


@pytest.fixture(autouse=True)
def production_switch(settings, monkeypatch, tune):
    tune(plain_shadow_rate=1.0)  # the root conftest turns it off for every other test
    settings.PERSONALIZATION_ENABLED = True
    settings.BRAINTRUST_LOGGING_ENABLED = True
    monkeypatch.setenv("ENVIRONMENT", "prod")
    plain_shadow.reset_pool()
    yield
    assert plain_shadow.wait_for_idle()
    plain_shadow.reset_pool()


@pytest.fixture
def bt(monkeypatch):
    fake = FakeLogger()
    monkeypatch.setattr(tracing, "get_logger", lambda: fake)
    monkeypatch.setattr(tracing, "flush", lambda: None)
    return fake


class FakeAgent:
    """Records each run's context; answers with a canned response (or `behaviour`)."""

    def __init__(self, behaviour=None):
        self.contexts = []
        self.behaviour = behaviour

    async def send_message(self, *, messages, core_prompt_id, on_progress, context, should_cancel):
        self.contexts.append(context)
        if self.behaviour:
            return await self.behaviour(context)
        get_cost_accumulator()._total += 0.002  # a guardrail call, counted outside the SDK
        return AgentResponse(
            content="A plain answer.",
            tool_calls=[],
            latency_ms=5,
            model="claude-test",
            trace_id="shadow_trace",
            total_cost_usd=0.01,
        )


@pytest.fixture
def shadow_agent(monkeypatch):
    agent = FakeAgent()
    monkeypatch.setattr(plain_shadow, "_agent", lambda: agent)
    return agent


def request(trace_id="turn_trace"):
    return plain_shadow.ShadowRequest(
        text="A made-up question.",
        core_prompt_id="core",
        context=MessageContext(
            session_id="sess-1",
            user_id=USER,
            profile_text="PROFILE",
            instructions_text="INSTRUCTIONS",
            personalization_meta={"personalized": True},
        ),
        pair_trace_id=trace_id,
    )


def pair_updates(bt, trace_id="turn_trace"):
    return [u for u in bt.updates if u["id"] == trace_id]


# ---- through the stream view --------------------------------------------------------------------


@pytest.fixture(name="scheduled")
def recorded_schedule(monkeypatch, stream):
    """Record what the view hands to `schedule`, instead of running it."""
    calls = []
    monkeypatch.setattr(plain_shadow, "schedule", lambda req: calls.append(req))
    return calls


@pytest.fixture
def stream():
    """Stub the services around the stream (the visible turn's agent answers "An answer.")."""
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
        yield agent
        for executor in executors:
            executor.shutdown(wait=True)


def send(session, message, *, user=USER, context=None, load_test=False):
    body = {
        "userId": create_test_token(user, SECRET),
        "sessionId": session,
        "messageId": message,
        "timestamp": timezone.now().isoformat(),
        "text": "A made-up question.",
        "isLoadTest": load_test,
    }
    if context:
        body["context"] = context
    with override_settings(CHATBOT_USER_TOKEN_SECRET=SECRET):
        response = APIClient().post("/api/v2/chat/stream", data=body, format="json")
    assert response.status_code == 200
    return b"".join(response.streaming_content).decode()


def test_a_personalized_turn_schedules_exactly_one_shadow(scheduled):
    store.set_instructions(USER, "Answer briefly.")
    assert "event: message" in send("sess-1", "m1")
    assert len(scheduled) == 1
    req = scheduled[0]
    assert req.pair_trace_id == "trace_1" and req.text == "A made-up question."
    assert req.context.instructions_text  # the turn's context; plain_context strips it


def test_a_plain_turn_schedules_none(scheduled):
    send("sess-1", "m1")  # no Profile, no Instructions
    assert scheduled == []


def test_the_plain_arm_a_load_test_and_the_lab_path_schedule_none(scheduled, settings):
    store.set_instructions(USER, "Answer briefly.")
    send("sess-1", "m1", context={"personalizationMode": "off"})
    send("sess-1", "m2", load_test=True)
    settings.PERSONALIZATION_ENABLED = False  # the lab path personalizes, but is never shadowed
    settings.PERSONALIZATION_OVERRIDE_ENABLED = True
    with patch.dict(
        "os.environ", {"ENVIRONMENT": "dev", "PERSONALIZATION_OVERRIDE_ALLOW_ALL": "true"}
    ):
        send("sess-1", "m3")
    assert scheduled == []


def test_end_to_end_the_shadow_runs_after_the_answer_and_saves_nothing(stream, shadow_agent, bt):
    store.set_instructions(USER, "Answer briefly.")
    body = send("sess-1", "m1")
    assert "event: message" in body and "A plain answer." not in body
    assert plain_shadow.wait_for_idle()
    (ctx,) = shadow_agent.contexts
    assert ctx.instructions_text is None and ctx.read_only
    assert ctx.personalization_meta["pair_trace_id"] == "trace_1"
    # One user message and one assistant message: the visible turn only.
    assert list(ChatMessage.objects.values_list("role", flat=True).order_by("id")) == [
        ChatMessage.Role.USER,
        ChatMessage.Role.ASSISTANT,
    ]
    assert ChatMessage.objects.filter(content__contains="A plain answer.").count() == 0
    outcome = pair_updates(bt, "trace_1")[0]["metadata"]["plain_shadow"]
    assert outcome["status"] == "done" and outcome["trace_id"] == "shadow_trace"


def test_the_shadow_talks_to_the_same_sefaria_as_the_request(monkeypatch, bt):
    seen = []

    async def record(context):
        seen.append(request_sefaria_base_url())
        raise RuntimeError("stop here")

    monkeypatch.setattr(plain_shadow, "_agent", lambda: FakeAgent(record))
    monkeypatch.setenv("CHATBOT_ALLOWED_SEFARIA_HOSTS", "www.sefariastaging-il.org")

    def view(_request):
        plain_shadow.schedule(request())

    middleware = SefariaBaseUrlMiddleware(view)
    for origin in ("https://www.sefariastaging-il.org", "https://elsewhere.example"):
        middleware(RequestFactory().post("/", headers={"Origin": origin}))
        assert plain_shadow.wait_for_idle()
    assert seen == ["https://www.sefariastaging-il.org", None]


def test_a_scheduling_error_does_not_touch_the_reply(scheduled, monkeypatch):
    store.set_instructions(USER, "Answer briefly.")

    def boom(req):
        raise RuntimeError("pool is gone")

    monkeypatch.setattr(plain_shadow, "schedule", boom)
    assert "event: message" in send("sess-1", "m1")


def test_eligibility():
    ok = {"user_id": USER, "is_anonymous": False, "is_load_test": False, "personalized": True}
    assert plain_shadow.eligible(**ok)
    assert not plain_shadow.eligible(**{**ok, "personalized": False})
    assert not plain_shadow.eligible(**{**ok, "is_anonymous": True})
    assert not plain_shadow.eligible(**{**ok, "user_id": "anon:abc"})
    assert not plain_shadow.eligible(**{**ok, "is_load_test": True})
    with suppress_tracing():
        assert not plain_shadow.eligible(**ok)
    with override_settings(BRAINTRUST_LOGGING_ENABLED=False):
        assert not plain_shadow.eligible(**ok)


# ---- the run ------------------------------------------------------------------------------------


def test_the_shadow_runs_plain_and_read_only_and_links_both_traces(shadow_agent, bt):
    assert plain_shadow.schedule(request()) == "scheduled"
    assert plain_shadow.wait_for_idle()
    (ctx,) = shadow_agent.contexts
    assert ctx.profile_text is None and ctx.instructions_text is None and ctx.read_only
    assert ctx.session_id == "sess-1" and ctx.user_id == USER  # the same ids the turn carries
    assert ctx.personalization_meta["plain_shadow"] is True
    assert ctx.personalization_meta["pair_trace_id"] == "turn_trace"
    assert ctx.personalization_meta["personalized"] is False
    (pair,) = pair_updates(bt)
    assert pair["metadata"]["plain_shadow_trace_id"] == "shadow_trace"
    outcome = pair["metadata"]["plain_shadow"]
    assert outcome["status"] == "done" and outcome["trace_id"] == "shadow_trace"
    assert outcome["cost_usd"] == pytest.approx(0.012) and outcome["model"] == "claude-test"
    assert "latency_ms" in outcome
    (shadow,) = pair_updates(bt, "shadow_trace")
    assert shadow["metrics"]["plain_shadow_cost_usd"] == pytest.approx(0.012)


def test_the_shadow_writes_nothing_to_chat_history(shadow_agent, bt):
    before = ChatMessage.objects.count()
    plain_shadow.schedule(request())
    assert plain_shadow.wait_for_idle()
    assert ChatMessage.objects.count() == before
    assert len(shadow_agent.contexts) == 1


def test_rate_zero_runs_and_records_nothing(shadow_agent, bt, tune):
    tune(plain_shadow_rate=0.0)
    assert plain_shadow.schedule(request()) is None
    assert plain_shadow.wait_for_idle()
    assert shadow_agent.contexts == [] and bt.updates == []


def test_sampling_is_deterministic_and_close_to_the_rate():
    keys = [f"trace_{n}" for n in range(2000)]
    first = [plain_shadow.sampled(k, 0.3) for k in keys]
    assert first == [plain_shadow.sampled(k, 0.3) for k in keys]
    assert 0.25 < sum(first) / len(keys) < 0.35
    assert all(plain_shadow.sampled(k, 1.0) for k in keys[:10])
    assert not any(plain_shadow.sampled(k, 0.0) for k in keys[:10])


def test_a_turn_left_out_by_the_rate_is_recorded(shadow_agent, bt, tune):
    tune(plain_shadow_rate=0.3)
    key = next(f"t{n}" for n in range(100) if not plain_shadow.sampled(f"t{n}", 0.3))
    assert plain_shadow.schedule(request(key)) == plain_shadow.NOT_SAMPLED
    assert shadow_agent.contexts == []
    assert pair_updates(bt, key)[0]["metadata"]["plain_shadow"] == {"status": "not_sampled"}


def test_the_daily_cap_skips_the_run_and_records_it(shadow_agent, bt, tune):
    tune(plain_shadow_per_day=1)
    plain_shadow.schedule(request("a"))
    assert plain_shadow.wait_for_idle()
    plain_shadow.schedule(request("b"))
    assert plain_shadow.wait_for_idle()
    assert len(shadow_agent.contexts) == 1
    assert pair_updates(bt, "b")[0]["metadata"]["plain_shadow"] == {"status": "over_limit"}
    assert LabQuota.objects.get(scope="plain_shadow").count == 1


def test_a_full_queue_drops_the_run_and_never_blocks(monkeypatch, bt, tune):
    tune(plain_shadow_workers=1, plain_shadow_queue=0)
    release = threading.Event()

    async def wait(context):
        await asyncio.to_thread(release.wait, 5)
        return AgentResponse(content="x", tool_calls=[], latency_ms=1, trace_id="s1")

    agent = FakeAgent(wait)
    monkeypatch.setattr(plain_shadow, "_agent", lambda: agent)
    assert plain_shadow.schedule(request("a")) == "scheduled"
    started = time.monotonic()
    assert plain_shadow.schedule(request("b")) == plain_shadow.DROPPED
    assert time.monotonic() - started < 0.5
    release.set()
    assert plain_shadow.wait_for_idle()
    assert pair_updates(bt, "b")[0]["metadata"]["plain_shadow"] == {"status": "dropped"}
    assert plain_shadow.schedule(request("c")) == "scheduled"  # the slot came back


def test_a_failure_is_isolated_and_recorded_with_its_class(monkeypatch, bt):
    async def fail(context):
        raise ConnectionError("model down")

    monkeypatch.setattr(plain_shadow, "_agent", lambda: FakeAgent(fail))
    assert plain_shadow.schedule(request()) == "scheduled"
    assert plain_shadow.wait_for_idle()
    outcome = pair_updates(bt)[0]["metadata"]["plain_shadow"]
    assert outcome["status"] == "failed" and outcome["error"] == "ConnectionError"


def test_a_quota_error_is_recorded_as_failed(shadow_agent, bt, monkeypatch):
    def broken(scope, checks):
        raise RuntimeError("database down")

    monkeypatch.setattr(plain_shadow.quota, "take_quotas", broken)
    plain_shadow.schedule(request())
    assert plain_shadow.wait_for_idle()
    assert shadow_agent.contexts == []
    outcome = pair_updates(bt)[0]["metadata"]["plain_shadow"]
    assert outcome["status"] == "failed" and outcome["error"] == "RuntimeError"


def test_a_slow_run_times_out(monkeypatch, bt, tune):
    tune(_validate=False, plain_shadow_timeout=0.1)

    async def slow(context):
        await asyncio.sleep(5)

    monkeypatch.setattr(plain_shadow, "_agent", lambda: FakeAgent(slow))
    plain_shadow.schedule(request())
    assert plain_shadow.wait_for_idle()
    assert pair_updates(bt)[0]["metadata"]["plain_shadow"]["status"] == "timeout"


# ---- the agent-layer pieces -------------------------------------------------------------------


def test_a_read_only_run_refuses_tools_that_change_the_account():
    executor = SefariaToolExecutor(client=MagicMock())
    executor.set_message_context(MessageContext(read_only=True))
    for name in ("create_source_sheet", "update_source_sheet", "update_topic_prompt"):
        result = asyncio.run(executor.execute(name, {"title": "t", "sources": []}))
        assert result.is_error and "not available in this session" in result.content[0]["text"]
    executor.client.create_source_sheet.assert_not_called()


def test_the_shadow_root_span_is_tagged():
    span = MagicMock()
    ctx = plain_shadow.plain_context(request().context, "turn_trace")
    BraintrustTraceLogger().log_input(bt_span=span, user_message="q", context=ctx, model="m")
    logged = span.log.call_args.kwargs
    assert "plain_shadow" in logged["tags"]
    assert logged["metadata"]["pair_trace_id"] == "turn_trace"
    assert logged["metadata"]["session_id"] == "sess-1" and logged["metadata"]["user_id"] == USER
