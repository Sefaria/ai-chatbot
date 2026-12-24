"""What the research prompt and its tools tell the model, where code cannot do it."""

import pytest

from research.agent import PROMPT, ResearchAgent
from research.budget import Budget
from research.models import ResearchRun
from research.report import check, parse

PROMPT_TEXT = " ".join(PROMPT.read_text(encoding="utf-8").split())


def schemas():
    run = ResearchRun(limit_tool_calls=40)
    return {t.name: t.schema for t in ResearchAgent(run, None, None, Budget(run)).tools()}


@pytest.mark.parametrize(
    "said",
    [
        "correct_report",
        "a Hebrew quote has no translation",
        "what a reader needs who reads nothing else",
        "the main dispute and who leads each side, in about four or five sentences in all",
        "Lesser voices, proofs and history belong in the findings",
        "never shortens the findings or leaves anything out of them",
        "Each short answer item cites the passages that say what it states",
        "whose text says it",
        "look at its links",
        "share a numbering",
        "as in the ref you read",
        "Not looked for in these searches:",
        "לא נבדק בחיפושים אלה:",
    ],
)
def test_the_research_prompt_says(said):
    assert said in PROMPT_TEXT
    assert "submit the whole report once more" not in PROMPT_TEXT


def test_every_tool_and_every_input_is_described():
    run = ResearchRun(limit_tool_calls=40)
    for tool in ResearchAgent(run, None, None, Budget(run)).tools():
        assert len(tool.description) > 80, tool.name
        for name, schema in tool.schema["properties"].items():
            assert schema.get("description"), f"{tool.name}.{name}"


def test_the_plan_tool_says_what_its_question_is_for():
    from research.planner import _schema

    question = _schema(may_ask=True)["properties"]["question"]

    assert "leave it out when you send a plan" in question["description"]


def test_the_translation_field_says_when_to_leave_it_out():
    quote = schemas()["submit_report"]["properties"]["short_answer"]["items"]["oneOf"][1]

    assert "Empty for a Hebrew quote" in quote["properties"]["translation"]["description"]


def test_the_short_answer_field_asks_for_the_answer_and_not_a_list_of_names():
    said = schemas()["submit_report"]["properties"]["short_answer"]["description"]

    assert "reads nothing else" in said
    assert "about four or five sentences in all" in said
    assert "findings" in said
    assert "two views are two items" not in PROMPT_TEXT


@pytest.mark.django_db
@pytest.mark.parametrize(
    "entry",
    ["Not looked for in these searches: a later code.", "לא נבדק בחיפושים אלה: ערוך השולחן"],
)
def test_what_was_not_looked_for_is_not_called_not_found(entry):
    from research.ledger import Ledger
    from research.tests.helpers import make_run

    report = parse({"title": "T", "short_answer": [], "findings": [], "not_found": [entry]})

    assert check(report, Ledger(make_run(language="he"))).report.not_found == [entry]
