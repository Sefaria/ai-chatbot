"""The planner's submit tool: a sound plan is taken, and a refusal says what was wrong."""

from decimal import Decimal

import pytest
from asgiref.sync import async_to_sync

from research.budget import Budget
from research.loop.scripted import ScriptedLoop
from research.planner import PROMPT, make_plan
from research.tests.helpers import make_run

pytestmark = pytest.mark.django_db

MODEL = "claude-sonnet-4-6"
LINES = ["When it is said", "How late", "Where they differ"]
ECHO = "How do the sources describe the evening Shema?"


def plan(*submissions, **fields):
    """What the planner makes of these submissions, and what it answered to each."""
    run = make_run(limit_cost_usd=Decimal("2"), **fields)
    steps = [{"tool": "submit_plan", "input": data} for data in submissions]
    loop = ScriptedLoop({"plan": steps, "research": []}, MODEL)
    result = async_to_sync(make_plan)(run, loop, Budget(run), lambda: False)
    return result, [reply for _, reply in loop.replies]


@pytest.mark.parametrize("fields", [{}, {"clarification": "Which period?"}])
def test_a_plan_is_taken_although_a_question_is_filled_in_too(fields):
    result, replies = plan({"language": "en", "plan": LINES, "question": ECHO}, **fields)

    assert (result.lines, result.question) == (LINES, "")
    assert not replies[0].is_error


@pytest.mark.parametrize(
    "data,said",
    [
        ({"plan": LINES}, 'language to "he" or "en"'),
        ({"language": "en"}, "neither a plan nor a question"),
        ({"language": "en", "plan": LINES[:2]}, "has 2 lines"),
        ({"language": "en", "plan": LINES * 2}, "has 6 lines"),
        ({"language": "en", "plan": "one line"}, "must be a list"),
        ({"language": "en", "plan": [*LINES, " "]}, "line 4 is empty"),
        ({"language": "en", "plan": [*LINES, "x" * 201]}, "line 4 is 201 characters"),
        ({"language": "en", "plan": [*LINES, 4]}, "line 4 is not text"),
        ({"language": "en", "plan": LINES[:2], "question": ECHO}, "has 2 lines"),
        ({"language": "en", "question": "x" * 401}, "question is 401 characters"),
        ({"language": "en", "question": 4}, "question is not text"),
    ],
)
def test_a_refusal_names_the_problem(data, said):
    result, replies = plan(data)

    assert result is None
    assert replies[0].is_error
    assert said in replies[0].text


def test_a_second_question_is_refused_as_such():
    result, replies = plan({"language": "en", "question": "Again?"}, clarification="Which period?")

    assert result is None
    assert "already asked" in replies[0].text


def test_the_prompt_says_a_plan_goes_without_a_question():
    assert "leave question out" in " ".join(PROMPT.read_text(encoding="utf-8").split())
