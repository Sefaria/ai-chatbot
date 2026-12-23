"""Search by meaning: its patience, its second try, the reason it was silent, and the check a
worker makes of it."""

import asyncio
import logging

import httpx
import pytest
from asgiref.sync import async_to_sync
from rest_framework.test import APIClient

from research import search
from research.backends.base import Hit
from research.models import ResearchWorker
from research.tests.helpers import STAFF_ID, token
from research.tests.test_sources import MEANING, Words, agent_for, call, events
from research.tests.worker_fixtures import worker

pytestmark = pytest.mark.django_db
HIT = [Hit("Genesis 1:1", "In the beginning")]


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(search, "MEANING_SECONDS", 0.2)
    monkeypatch.setattr(search, "RETRY_PAUSE", 0)


async def _hang():
    await asyncio.sleep(30)


def in_turn(*answers):
    left = list(answers)

    async def answer():
        value = left.pop(0)
        if callable(value):
            return await value()
        if isinstance(value, BaseException):
            raise value
        return value

    return answer


def searches(agent):
    return {s["name"]: s for s in events(agent)[0][1]["searches"]}


def test_it_is_given_longer_than_the_word_search(sefaria_tools, monkeypatch):
    monkeypatch.setattr(search, "SEARCH_SECONDS", 0.02)

    async def late():
        await asyncio.sleep(0.1)
        return MEANING

    sefaria_tools.meaning = late
    agent = agent_for(Words(HIT))

    reply = call(agent, "find", query="q")

    assert "[meaning]" in reply.text and "[words]" in reply.text
    assert len(sefaria_tools.asked("semantic_search")) == 1


@pytest.mark.parametrize("first", [502, 503, 504, _hang, httpx.ReadTimeout("late")])
def test_a_passing_failure_gets_one_second_try(sefaria_tools, first):
    async def status():
        return first

    sefaria_tools.meaning = in_turn(status if isinstance(first, int) else first, MEANING)
    agent = agent_for(Words(HIT))

    reply = call(agent, "find", query="q")

    assert "[meaning]" in reply.text and "[words]" in reply.text
    assert searches(agent)["meaning"]["hits"] == 1
    assert len(sefaria_tools.asked("semantic_search")) == 2


@pytest.mark.parametrize(
    ("failure", "key", "reason", "asked"),
    [
        (401, "", "no_key", 1),
        (403, "", "no_key", 1),
        (401, "a-test-key", "refused", 1),
        (403, "a-test-key", "refused", 1),
        (504, "", "slow", 2),
        (_hang, "", "slow", 2),
        (503, "", "failed", 2),
        (500, "", "failed", 1),
    ],
)
def test_the_reason_is_told(sefaria_tools, caplog, monkeypatch, failure, key, reason, asked):
    sefaria_tools.meaning, sefaria_tools.key = failure, key
    agent = agent_for(Words(HIT))

    monkeypatch.setattr(logging.getLogger("chat"), "propagate", True)  # for caplog
    with caplog.at_level(logging.WARNING, "chat.research"):
        reply = call(agent, "find", query="a private question")

    assert "[words]" in reply.text
    assert searches(agent)["meaning"]["failed"] == reason
    assert len(sefaria_tools.asked("semantic_search")) == asked
    assert f"reason={reason}" in caplog.text
    assert "private" not in caplog.text and "a-test-key" not in caplog.text


def test_no_second_try_when_the_run_has_no_time_for_it(sefaria_tools, settings):
    sefaria_tools.meaning = 503
    settings.DEEP_RESEARCH_REPORT_RESERVE_SECONDS = 150
    agent = agent_for(Words(HIT), limit_seconds=300)
    agent.run.limit_seconds = 0

    with pytest.raises(httpx.HTTPStatusError):
        async_to_sync(agent.sefaria.by_meaning)("q", may_retry=lambda: agent.budget.time_for(14))

    assert len(sefaria_tools.asked("semantic_search")) == 1


# --- The check a worker makes ---


@pytest.fixture
def checked(sefaria_tools, research_on):
    def run(answer=MEANING, key=""):
        sefaria_tools.meaning, sefaria_tools.key = answer, key
        one = worker()
        one.check_meaning()
        one.heartbeat()
        return one

    return run


@pytest.mark.parametrize(
    ("answer", "key", "result"),
    [
        (MEANING, "k", "ok"),
        (401, "", "no_key"),
        (403, "a-test-key", "refused"),
        (_hang, "", "slow"),
        (500, "", "failed"),
        ({"odd": 1}, "", "failed"),
    ],
)
def test_the_worker_checks_search_by_meaning(checked, caplog, monkeypatch, answer, key, result):
    monkeypatch.setattr(logging.getLogger("chat"), "propagate", True)
    with caplog.at_level(logging.INFO, "chat.research"):
        checked(answer, key)

    row = ResearchWorker.objects.get()
    assert row.meaning_check == result and row.meaning_checked_at
    assert f"semantic check={result} seconds=" in caplog.text


def test_it_is_repeated_only_while_it_is_not_ok(checked, sefaria_tools, monkeypatch):
    one = checked(500)
    one.check_meaning()  # too soon
    assert len(sefaria_tools.asked("semantic_search")) == 1

    monkeypatch.setattr("research.worker.MEANING_RECHECK_SECONDS", 0)
    sefaria_tools.meaning = MEANING
    one.check_meaning()
    one.check_meaning()

    assert len(sefaria_tools.asked("semantic_search")) == 2
    assert one.meaning == "ok"


@pytest.mark.parametrize(
    ("show", "staff", "shown"), [(True, False, True), (False, True, True), (False, False, False)]
)
def test_the_capability_answer_shows_it_in_previews_and_to_staff(
    checked, research_on, show, staff, shown
):
    checked(401)
    research_on.DEEP_RESEARCH_SHOW_CHECKS = show
    research_on.DEEP_RESEARCH_MODE = "all"
    research_on.DEEP_RESEARCH_STAFF_USER_IDS = [STAFF_ID] if staff else []

    body = (
        APIClient().post("/api/v2/research/capability", {"userId": token()}, format="json").json()
    )

    assert body.get("semanticCheck") == ("no_key" if shown else None)
