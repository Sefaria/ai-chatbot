"""What is checked before the guardrail call is paid for, and who is charged when it was."""

from decimal import Decimal

import pytest
from asgiref.sync import async_to_sync
from django.db.models import F, Sum
from rest_framework.test import APIClient

from chat.models import ChatMessage
from research import limits, planner
from research.budget import Budget, price
from research.loop.base import Usage
from research.models import ResearchRun
from research.tests.helpers import STAFF_ID, make_run, token

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("research_on")]

PLAN = ["a", "b", "c"]
COST = Decimal("0.0015")
WAITING = [
    ("needs_answer", "answer", {"text": "Yes"}),
    ("plan_ready", "start", {"plan": ["Other"]}),
]


def post(path, **body):
    body = {"userId": token(), **body}
    return APIClient().post(f"/api/v2/research/{path}", body, format="json")


def create(**body):
    return post("runs", **{"sessionId": "s1", "messageId": "m1", "text": "A question?", **body})


@pytest.fixture
def guard(monkeypatch):
    """A paid guardrail that allows; `meanwhile` is what other requests do during the call."""

    class Guard:
        calls = 0
        meanwhile = None

        def __call__(self, text, context=""):
            self.calls += 1
            if self.meanwhile:
                self.meanwhile()
            return COST

    stub = Guard()
    monkeypatch.setattr(planner, "guard", stub)
    return stub


def fill_the_slots():
    for _ in range(2):
        make_run(user="3003", status="queued")


def spent():
    return ResearchRun.objects.aggregate(n=Sum("cost_usd"))["n"] or 0


def test_a_busy_site_is_told_before_the_guardrail_is_paid(guard):
    waiting = [make_run(status=status, plan=PLAN) for status, _, _ in WAITING]
    fill_the_slots()

    assert create().status_code == 429
    for run, (_, path, body) in zip(waiting, WAITING, strict=True):
        assert post(f"runs/{run.id}/{path}", **body).status_code == 429
    assert guard.calls == 0


@pytest.mark.parametrize(
    "taken", [{"session_id": "s1", "status": "queued"}, {"message_id": "m1", "status": "done"}]
)
def test_a_duplicate_is_told_before_the_guardrail_is_paid(guard, taken):
    make_run(**taken)

    assert create().status_code == 409
    assert guard.calls == 0


def test_a_create_refused_after_the_check_still_costs(guard, research_on):
    guard.meanwhile = fill_the_slots

    response = create()

    assert (response.status_code, response.json()["error"]) == (429, "busy")
    assert spent() == COST
    assert not ChatMessage.objects.exists()
    assert limits.runs_left([f"user-{STAFF_ID}"]) == 3
    assert post("active", sessionId="s1").json() == {"run": None}


@pytest.mark.parametrize("status,path,body", WAITING)
def test_an_answer_or_plan_refused_after_the_check_still_costs(guard, status, path, body):
    run = make_run(status=status, plan=PLAN)
    guard.meanwhile = fill_the_slots

    assert post(f"runs/{run.id}/{path}", **body).status_code == 429

    run.refresh_from_db()
    assert (run.status, run.cost_usd) == (status, COST)


@pytest.mark.parametrize("status,path,body", WAITING)
def test_two_requests_at_once_lose_no_charge(guard, status, path, body):
    run = make_run(status=status, plan=PLAN)
    other = Decimal("0.5")
    row = ResearchRun.objects.filter(pk=run.pk)
    guard.meanwhile = lambda: row.update(cost_usd=F("cost_usd") + other)

    assert post(f"runs/{run.id}/{path}", **body).status_code == 200

    assert row.get().cost_usd == other + COST


def test_the_worker_adds_to_the_cost_and_does_not_write_over_it():
    run = make_run(status="running")
    budget = Budget(run)
    row = ResearchRun.objects.filter(pk=run.pk)
    model, usage = "claude-haiku-4-5-20251001", Usage(1000, 100)

    async_to_sync(budget.on_usage)("m1", model, usage)
    row.update(cost_usd=F("cost_usd") + COST)  # the web request, meanwhile
    async_to_sync(budget.on_usage)("m2", model, usage)

    assert row.get().cost_usd == 2 * price(model, usage) + COST
