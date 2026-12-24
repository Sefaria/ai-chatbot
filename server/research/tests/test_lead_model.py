"""The lead model a person may choose, and what happens when Opus is refused."""

import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from asgiref.sync import async_to_sync
from django.core.management import CommandError, call_command
from rest_framework.test import APIClient

from research.loop.claude_sdk import ClaudeSDKLoop
from research.loop.refusal import ApiResult
from research.loop.scripted import ScriptedLoop
from research.models import ResearchPreference, ResearchRun
from research.tests.helpers import token
from research.tests.worker_fixtures import PLAN, PLANNED, RESEARCH, library, queued, reload
from research.worker import Worker

pytestmark = pytest.mark.django_db
OPUS, SONNET = "claude-opus-5-6", "claude-sonnet-5-6"
CHOICES = [OPUS, SONNET]


@pytest.fixture
def choice(research_on):
    research_on.DEEP_RESEARCH_MODEL_CHOICES = CHOICES
    research_on.DEEP_RESEARCH_MODEL = OPUS
    research_on.DEEP_RESEARCH_MAX_COST_USD = Decimal("10")
    return research_on


def post(path, **body):
    return APIClient().post(f"/api/v2/research/{path}", {"userId": token(), **body}, format="json")


def create(message="m1"):
    return post("runs", sessionId="s1", messageId=message, text="A question?")


def test_with_no_list_there_is_no_choice(research_on):
    for body in (post("capability").json(), post("preferences").json()):
        assert "models" not in body and "model" not in body
    assert post("preferences", model=OPUS).status_code == 400
    assert "model" not in create().json()


def test_the_choices_are_listed_with_the_default(choice):
    for body in (post("capability").json(), post("preferences").json()):
        assert body["models"] == CHOICES and body["model"] == OPUS


def test_a_choice_is_kept_and_leaves_the_sources_alone(choice):
    post("preferences", sources=["semantic"])

    body = post("preferences", model=SONNET).json()

    assert body["model"] == SONNET and body["sources"]["pageindex"] is False
    assert post("preferences", sources=["pageindex"]).json()["model"] == SONNET
    assert ResearchPreference.objects.get().model == SONNET


def test_a_model_outside_the_list_is_refused(choice):
    assert post("preferences", model="claude-opus-4-6").status_code == 400


def test_a_stored_choice_that_left_the_list_gives_the_default(choice):
    post("preferences", model=SONNET)
    choice.DEEP_RESEARCH_MODEL_CHOICES = [OPUS]

    assert post("capability").json()["model"] == OPUS


def test_the_run_carries_the_choice_made_when_it_was_created(choice):
    post("preferences", model=SONNET)

    body = create().json()
    post("preferences", model=OPUS)

    assert body["model"] == SONNET and body["modelFallbackFrom"] is None
    assert ResearchRun.objects.get().model == SONNET


class Loop(ScriptedLoop):
    """Says which model each run of it used."""

    def __init__(self, research=RESEARCH, plan=(PLANNED,), model=SONNET):
        super().__init__({"plan": list(plan), "research": list(research)}, model)
        self.used = []

    async def run(self, *args):
        self.used.append(self.model)
        if self.model == OPUS and self.refuses:
            return await self.refused(*args)
        return await super().run(*args)

    refuses = False

    async def refused(self, *args):
        return ApiResult("", "error", api_status=400)


def test_the_worker_uses_the_runs_model(choice):
    loop = Loop()
    run = queued(model=OPUS)

    Worker(loop, library).run_once()

    run = reload(run)
    assert loop.used == [OPUS]
    assert run.status == "done" and run.report["stats"]["model"] == OPUS
    assert "modelFallbackFrom" not in run.report["stats"]


@pytest.mark.parametrize("planning", [False, True])
def test_a_refused_opus_falls_back_to_sonnet_once(choice, planning):
    loop = Loop()
    loop.refuses = True
    run = queued(model=OPUS)
    if planning:
        ResearchRun.objects.update(status="planning", plan=[])

    Worker(loop, library).run_once()

    run = reload(run)
    assert loop.used == [OPUS, SONNET]
    assert (run.model, run.model_fallback_from) == (SONNET, OPUS)
    if planning:
        assert run.status == "plan_ready" and run.plan == PLAN
    else:
        assert run.report["stats"]["model"] == SONNET
        assert run.report["stats"]["modelFallbackFrom"] == OPUS


def test_an_error_after_the_model_answered_is_not_a_refusal(choice):
    loop = Loop(research=[{"tool": "find", "input": {"query": "q"}}, {"api_error": 400}])
    run = queued(model=OPUS)

    Worker(loop, library).run_once()

    assert loop.used == [OPUS] and reload(run).model_fallback_from == ""


def test_the_sdk_loop_takes_a_model_and_reports_the_status():
    from claude_agent_sdk import ResultMessage

    class Client:
        def __init__(self, options):
            assert options.model == OPUS

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def query(self, prompt):
            pass

        async def receive_response(self):
            yield ResultMessage(
                subtype="success",
                duration_ms=1,
                duration_api_ms=1,
                is_error=True,
                num_turns=1,
                session_id="x",
                api_error_status=400,
            )

    loop = ClaudeSDKLoop(SONNET, Client).with_model(OPUS)
    from research.loop.base import Limits

    async def nothing(*args):
        pass

    result = async_to_sync(loop.run)("s", "p", [], Limits(1, Decimal(1)), lambda: False, nothing)

    assert result.api_status == 400 and result.ended == "error"


@pytest.mark.parametrize(
    ("choices", "default", "why"),
    [
        ([OPUS, "claude-unpriced"], OPUS, "no price"),
        ([SONNET], OPUS, "DEEP_RESEARCH_MODEL_CHOICES"),
    ],
)
def test_the_worker_refuses_to_start(choice, choices, default, why):
    choice.RESEARCH_LOOP = "claude"
    choice.DEEP_RESEARCH_MODEL_CHOICES, choice.DEEP_RESEARCH_MODEL = choices, default

    with pytest.raises(CommandError, match=why):
        call_command("run_research_worker")


def planned(model_before, **fields) -> str:
    """A run whose plan waits, created while the person's choice was `model_before`."""
    post("preferences", model=model_before)
    run_id = create().json()["id"]
    ResearchRun.objects.update(status="plan_ready", plan=PLAN, **fields)
    return run_id


def test_a_choice_made_while_the_plan_waits_is_the_one_used_and_recorded(choice):
    run_id = planned(OPUS)
    post("preferences", model=SONNET)

    body = post(f"runs/{run_id}/start").json()

    assert body["model"] == SONNET
    loop = Loop()
    Worker(loop, library).run_once()
    run = ResearchRun.objects.get()
    assert loop.used == [SONNET] and run.model == SONNET
    assert run.report["stats"]["model"] == SONNET


def test_start_does_not_go_back_to_an_opus_refused_while_planning(choice):
    run_id = planned(OPUS, model=SONNET, model_fallback_from=OPUS)

    body = post(f"runs/{run_id}/start").json()

    assert (body["model"], body["modelFallbackFrom"]) == (SONNET, OPUS)


def test_a_model_picked_after_the_fallback_is_taken(choice):
    other = "claude-opus-4-6"
    choice.DEEP_RESEARCH_MODEL_CHOICES = [*CHOICES, other]
    run_id = planned(OPUS, model=SONNET, model_fallback_from=OPUS)
    post("preferences", model=other)

    body = post(f"runs/{run_id}/start").json()

    assert (body["model"], body["modelFallbackFrom"]) == (other, None)


@pytest.mark.parametrize(
    "env, model, choices",
    [
        ({}, OPUS, [OPUS, SONNET]),
        ({"DEEP_RESEARCH_MODEL": SONNET}, SONNET, [OPUS, SONNET]),
        ({"DEEP_RESEARCH_MODEL": "claude-sonnet-4-6"}, "claude-sonnet-4-6", []),
        ({"DEEP_RESEARCH_MODEL_CHOICES": ""}, OPUS, []),
        ({"DEEP_RESEARCH_MODEL_CHOICES": SONNET}, SONNET, [SONNET]),
    ],
)
def test_opus_leads_by_default_and_sonnet_may_be_chosen(env, model, choices):
    clean = {k: v for k, v in os.environ.items() if not k.startswith("DEEP_RESEARCH_MODEL")}
    code = (
        "import json; from chatbot_server import settings as s;"
        "print(json.dumps([s.DEEP_RESEARCH_MODEL, s.DEEP_RESEARCH_MODEL_CHOICES]))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        env={**clean, "DJANGO_DEBUG": "True", **env},
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert json.loads(out.splitlines()[-1]) == [model, choices]
