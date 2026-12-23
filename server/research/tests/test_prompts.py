"""What the research prompt and its tools tell the model, where code cannot do it."""

import pytest

from research.agent import PROMPT, ResearchAgent
from research.budget import Budget
from research.models import ResearchRun

PROMPT_TEXT = " ".join(PROMPT.read_text(encoding="utf-8").split())


def schemas():
    run = ResearchRun(limit_tool_calls=40)
    return {t.name: t.schema for t in ResearchAgent(run, None, None, Budget(run)).tools()}


@pytest.mark.parametrize(
    "said",
    [
        "correct_report",
        "Each short answer item says one thing",
    ],
)
def test_the_research_prompt_says(said):
    assert said in PROMPT_TEXT
    assert "submit the whole report once more" not in PROMPT_TEXT
