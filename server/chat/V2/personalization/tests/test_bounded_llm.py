"""The Profile job's model budget: one deadline, transient errors retried at most twice, nothing
else retried, and every call (never-store checks included) in the run's cost. Fake model only."""

import json

import anthropic
import httpx
import pytest

from chat.models import ProfileWriterRun
from chat.V2.personalization import profile_job
from chat.V2.personalization.llm import (
    BoundedLLMClient,
    FakeLLMClient,
    MeteredLLMClient,
    Usage,
    is_transient,
)

from .test_update_job import USER, good, model, run, seed

_REQUEST = httpx.Request("POST", "https://api.example.invalid/v1/messages")


def status_error(code: int) -> anthropic.APIStatusError:
    cls = {429: anthropic.RateLimitError, 500: anthropic.InternalServerError}.get(
        code, anthropic.APIStatusError
    )
    return cls("made-up error", response=httpx.Response(code, request=_REQUEST), body=None)


def failing(errors, then="ok"):
    """A fake whose first calls raise `errors` in order, then answer `then`."""
    queue = list(errors)

    def respond(system, user):
        if queue:
            raise queue.pop(0)
        return then

    return FakeLLMClient(respond)


def call(client):
    return client.complete(
        system="a made-up system prompt",
        user="a made-up question",
        model="claude-haiku-4-5",
        timeout=20,
    )


@pytest.mark.parametrize(
    "exc, expected",
    [
        (status_error(429), True),
        (status_error(500), True),
        (status_error(529), True),
        (anthropic.APITimeoutError(request=_REQUEST), True),
        (anthropic.APIConnectionError(request=_REQUEST), True),
        (status_error(400), False),
        (status_error(401), False),
        (TimeoutError("budget"), False),
        (ValueError("bad json"), False),
    ],
)
def test_only_timeouts_429_and_5xx_are_transient(exc, expected):
    assert is_transient(exc) is expected


def test_a_transient_error_is_retried_with_backoff():
    sleeps = []
    fake = failing([status_error(429), status_error(503)])
    client = BoundedLLMClient(fake, 60, retries=2, sleep=sleeps.append)
    assert call(client).text == "ok"
    assert len(fake.calls) == 3 and sleeps == [1.0, 2.0]


def test_at_most_two_retries():
    fake = failing([status_error(500)] * 5)
    client = BoundedLLMClient(fake, 60, retries=2, sleep=lambda _: None)
    with pytest.raises(anthropic.InternalServerError):
        call(client)
    assert len(fake.calls) == 3


def test_a_non_transient_error_is_never_retried():
    fake = failing([status_error(400)])
    client = BoundedLLMClient(fake, 60, retries=2, sleep=lambda _: None)
    with pytest.raises(anthropic.APIStatusError):
        call(client)
    assert len(fake.calls) == 1


def test_no_retry_when_the_backoff_would_pass_the_deadline():
    fake = failing([status_error(429)])
    client = BoundedLLMClient(fake, 0.5, retries=2, backoff=1.0, sleep=lambda _: None)
    with pytest.raises(anthropic.RateLimitError):
        call(client)
    assert len(fake.calls) == 1


def test_each_call_gets_at_most_the_time_left():
    fake = failing([])
    call(BoundedLLMClient(fake, 5))
    assert 0 < fake.calls[0]["timeout"] <= 5


def test_a_spent_budget_fails_without_a_call():
    fake = failing([])
    client = BoundedLLMClient(fake, 0)
    with pytest.raises(TimeoutError):
        call(client)
    assert fake.calls == []


def test_metered_client_sums_every_call():
    usage = Usage()
    client = MeteredLLMClient(failing([]), usage)
    call(client)
    call(client)
    assert usage.input_tokens > 0 and usage.cost_usd > 0
    one = Usage()
    call(MeteredLLMClient(failing([]), one))
    assert usage.cost_usd == pytest.approx(2 * one.cost_usd)


@pytest.mark.django_db
def test_the_job_turns_sdk_retries_off_and_bounds_its_own(settings, monkeypatch):
    settings.PERSONALIZATION_JEV_GATE = "off"
    monkeypatch.setattr("time.sleep", lambda _: None)
    seed()
    inner = model(good())
    real = inner.complete
    errors = [status_error(429), status_error(502)]
    sdk_retries = []

    class Client:
        def with_max_retries(self, n):
            sdk_retries.append(n)
            return self

        def complete(self, **kw):
            if errors:
                inner.calls.append(kw)
                raise errors.pop(0)
            return real(**kw)

    assert run(Client()).status == "applied"
    assert sdk_retries == [0]
    assert all(0 < c["timeout"] <= 20 for c in inner.calls)


@pytest.mark.django_db
def test_an_invalid_reply_is_corrected_once_and_never_retried_as_transient(settings):
    settings.PERSONALIZATION_JEV_GATE = "off"
    seed()
    llm = model("not json")
    result = run(llm)
    assert result.status == "failed" and result.reason == "validation_failed_kept_current"
    assert len([c for c in llm.calls if "yes or no" not in c["system"]]) == 2


@pytest.mark.django_db
def test_the_run_cost_includes_the_never_store_checks(settings):
    settings.PERSONALIZATION_JEV_GATE = "off"
    seed()
    llm = model(good())
    result = run(llm)
    assert result.status == "applied"
    checks = [c for c in llm.calls if "yes or no" in c["system"]]
    assert checks  # two new sections, two checks
    expected = Usage()
    for c in llm.calls:
        text = "no" if "yes or no" in c["system"] else good()
        tokens_in, tokens_out = (len(c["system"]) + len(c["user"])) // 4, len(text) // 4
        expected.input_tokens += tokens_in
        expected.output_tokens += tokens_out
    row = ProfileWriterRun.objects.get(user_id=USER)
    assert row.input_tokens == expected.input_tokens
    assert row.output_tokens == expected.output_tokens
    assert float(row.cost_usd) == pytest.approx(result.cost_usd)
    assert json.loads(row.extraction)["prompts_read"] == 3
    assert profile_job.OVER_LIMIT == "over_limit"
