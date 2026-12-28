"""The guardrail on the question, the answer and an edited plan."""

from decimal import Decimal
from unittest.mock import patch

import pytest
from rest_framework.test import APIClient

from chat.models import ChatMessage
from chat.V2.guardrail.guardrail_service import GuardrailResult
from chat.V2.pricing import get_cost_accumulator
from chat.V2.prompts.prompt_fragments import (
    GUARDRAIL_REJECTION_FALLBACK,
    GUARDRAIL_UNAVAILABLE_REASON,
)
from research.models import ResearchRun
from research.tests.helpers import make_run, token

pytestmark = pytest.mark.django_db
HAIKU = "claude-haiku-4-5-20251001"
PLAN = ["a", "b", "c"]


class Gate:
    """A guardrail service that costs money and records what it was shown."""

    def __init__(self, allowed=True, reason=""):
        self.result = GuardrailResult(allowed=allowed, reason=reason)
        self.seen = []

    def check_message(self, message):
        self.seen.append(message)
        get_cost_accumulator().add(HAIKU, 1000, 100)
        return self.result


def gate(**kwargs):
    service = Gate(**kwargs)
    patcher = patch("chat.V2.agent.guardrail_gate.get_guardrail_service", return_value=service)
    return service, patcher


def post(path, **body):
    body = {"userId": token(), **body}
    return APIClient().post(f"/api/v2/research/{path}", body, format="json")


def create():
    return post("runs", sessionId="s1", messageId="m1", text="A question?")


def test_a_refused_question_creates_nothing_and_gets_the_public_wording(research_on):
    service, patcher = gate(allowed=False, reason="That is outside what I can help with.")

    with patcher:
        response = create()

    assert response.status_code == 422
    assert response.json() == {
        "error": "not_allowed_question",
        "message": "That is outside what I can help with.",
    }
    assert service.seen == ["A question?"]
    assert not ResearchRun.objects.exists() and not ChatMessage.objects.exists()


def test_an_internal_reason_is_never_shown(research_on):
    _, patcher = gate(allowed=False, reason=GUARDRAIL_UNAVAILABLE_REASON)

    with patcher:
        response = create()

    assert response.json()["message"] == GUARDRAIL_REJECTION_FALLBACK


def test_the_check_counts_against_the_run(research_on):
    _, patcher = gate()

    with patcher:
        assert create().status_code == 201

    assert ResearchRun.objects.get().cost_usd == Decimal("0.0015")


def test_the_answer_to_the_question_is_checked(research_on):
    run = make_run(status="needs_answer", clarification="Which period?")
    service, patcher = gate()

    with patcher:
        assert post(f"runs/{run.id}/answer", text="The early one").status_code == 200

    assert "Which period?" in service.seen[0] and service.seen[0].endswith("The early one")
    assert ResearchRun.objects.get().cost_usd == Decimal("0.0015")


def test_a_skip_and_an_unedited_plan_are_not_checked(research_on):
    asked = make_run(status="needs_answer")
    planned = make_run(status="plan_ready", plan=PLAN)
    service, patcher = gate(allowed=False)

    with patcher:
        assert post(f"runs/{asked.id}/answer", skip=True).status_code == 200
        assert post(f"runs/{planned.id}/start", plan=PLAN).status_code == 200

    assert service.seen == []


@pytest.mark.parametrize(
    "status,path,body",
    [("needs_answer", "answer", {"text": "No"}), ("plan_ready", "start", {"plan": ["Other"]})],
)
def test_a_refused_answer_or_plan_changes_nothing(research_on, status, path, body):
    run = make_run(status=status, plan=PLAN)
    _, patcher = gate(allowed=False, reason="No.")

    with patcher:
        response = post(f"runs/{run.id}/{path}", **body)

    assert response.status_code == 422
    run.refresh_from_db()
    assert (run.status, run.plan) == (status, PLAN)


def test_the_wrong_state_is_told_before_anything_is_paid_for(research_on):
    run = make_run(status="queued", plan=PLAN)
    service, patcher = gate()

    with patcher:
        assert post(f"runs/{run.id}/answer", text="x").status_code == 409
        assert post(f"runs/{run.id}/start", plan=["Other"]).status_code == 409

    assert service.seen == []


@pytest.mark.parametrize(
    "status,path,body",
    [("needs_answer", "answer", {"text": "No"}), ("plan_ready", "start", {"plan": ["Other"]})],
)
def test_a_refused_text_still_counts_against_the_run(research_on, status, path, body):
    run = make_run(status=status, plan=PLAN)
    _, patcher = gate(allowed=False, reason="No.")

    with patcher:
        post(f"runs/{run.id}/{path}", **body)

    run.refresh_from_db()
    assert run.cost_usd == Decimal("0.0015")
