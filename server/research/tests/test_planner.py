"""The planner's submit tool: a sound plan is taken, and a refusal says what was wrong."""

from decimal import Decimal

import pytest
from asgiref.sync import async_to_sync

from research.budget import Budget
from research.loop.scripted import ScriptedLoop
from research.planner import PROMPT, _schema, make_plan
from research.tests.helpers import make_run

pytestmark = pytest.mark.django_db

MODEL = "claude-sonnet-4-6"
STEPS = [
    {"title": t, "points": ["What the Mishnah says", "Who differs"]}
    for t in ("When it is said", "How late", "Where they differ")
]
LINES = [f"{s['title']}\n- What the Mishnah says\n- Who differs" for s in STEPS]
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
    result, replies = plan({"language": "en", "plan": STEPS, "question": ECHO}, **fields)

    assert (result.lines, result.question) == (LINES, "")
    assert not replies[0].is_error


@pytest.mark.parametrize(
    "data,said",
    [
        ({"plan": STEPS}, 'language to "he" or "en"'),
        ({"language": "en"}, "neither a plan nor a question"),
        ({"language": "en", "plan": STEPS[:2]}, "has 2 steps"),
        ({"language": "en", "plan": STEPS * 3}, "has 9 steps"),
        ({"language": "en", "plan": "one line"}, "must be a list"),
        ({"language": "en", "plan": [*STEPS, "a line"]}, "Step 4 is not a title with points"),
        ({"language": "en", "plan": STEPS[:2], "question": ECHO}, "has 2 steps"),
        ({"language": "en", "question": "x" * 401}, "question is 401 characters"),
        ({"language": "en", "question": 4}, "question is not text"),
    ],
)
def test_a_refusal_names_the_problem(data, said):
    result, replies = plan(data)

    assert result is None
    assert replies[0].is_error
    assert said in replies[0].text


@pytest.mark.parametrize(
    "extra,title",
    [
        ({"title": "The time for the  evening Shema."}, "The time for the evening Shema"),
        ({"title": "זמן קריאת שמע של ערבית?"}, "זמן קריאת שמע של ערבית"),
        ({"title": "x" * 80}, "x" * 80),
        ({}, ""),
        ({"title": " "}, ""),
        ({"title": 4}, ""),
        ({"title": "x" * 81}, "x" * 80),
        ({"title": "evening " * 11}, ("evening " * 10).strip()),
    ],
)
def test_the_title_is_taken_and_a_plan_without_one_is_too(extra, title):
    result, replies = plan({"language": "en", "plan": STEPS, **extra})

    assert (result.lines, result.title) == (LINES, title)
    assert not replies[0].is_error


def test_the_plan_tool_asks_for_a_title_and_short_steps():
    properties = _schema(may_ask=False)["properties"]

    assert "Send with a plan" in properties["title"]["description"]
    assert properties["plan"]["items"]["properties"]["title"]["maxLength"] == 90
    assert "Aim for 60 characters" in PROMPT.read_text(encoding="utf-8")


def test_a_second_question_is_refused_as_such():
    result, replies = plan({"language": "en", "question": "Again?"}, clarification="Which period?")

    assert result is None
    assert "already asked" in replies[0].text
