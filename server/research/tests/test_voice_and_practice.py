"""The report's voice, and what the research is told about practice today."""

import json

import pytest

from research.absent import PATH, absent_works
from research.agent import system_prompt
from research.ledger import Ledger
from research.planner import PROMPT as PLAN_PROMPT
from research.report import check, parse
from research.sources import SOURCES
from research.tests.helpers import make_run


def said(language: str) -> str:
    return " ".join(system_prompt(SOURCES, language).split())


@pytest.mark.parametrize("language", ["en", "he"])
def test_every_report_is_told_how_to_sound(language):
    text = said(language)

    assert "## Voice" in text
    assert "Never move it into your own sentence" in text
    assert "Say no more strongly than the passage does" in text
    assert "<!--" not in text and "{absent_works}" not in text


def test_the_hebrew_part_is_sent_for_a_hebrew_report_only():
    assert "בשפה של ספר הלכה נגיש" in said("he")
    assert "בשפה של ספר הלכה נגיש" not in said("en")


def test_the_research_prompt_has_the_practice_part():
    text = said("en")

    assert "## Practice today" in text
    assert "Sephardi, Ashkenazi and Yemenite" in text
    assert "do not ask" in text
    assert "No single survey work stands for all views" in text
    assert "what appears here is as reported by" in text
    assert "not found in this research" in text


def test_the_list_of_absent_works_loads_into_the_prompt():
    works = json.loads(PATH.read_text(encoding="utf-8"))

    assert absent_works() == works
    assert {"Yabia Omer", "Igrot Moshe", "Minchat Shlomo"} <= {w["en"] for w in works}
    for work in works:
        assert work["en"] in said("en") and work["he"] in said("en")


def test_the_plan_has_a_line_for_today():
    text = " ".join(PLAN_PROMPT.read_text(encoding="utf-8").split())

    assert "one line is for recent authorities and customs" in text
    assert "Do not ask which community" in text


@pytest.mark.django_db
@pytest.mark.parametrize(
    "language, entry",
    [
        ("en", "Not in Sefaria's library: Igrot Moshe."),
        ("he", "אינו בספריית ספריא: אגרות משה."),
    ],
)
def test_a_listed_work_is_said_to_be_absent_from_the_library(language, entry):
    report = parse({"title": "T", "short_answer": [], "findings": [], "not_found": [entry]})

    assert check(report, Ledger(make_run(language=language))).report.not_found == [entry]


@pytest.mark.django_db
def test_an_unlisted_work_is_only_not_found():
    entry = "Not in Sefaria's library: Meshiv Davar."
    report = parse({"title": "T", "short_answer": [], "findings": [], "not_found": [entry]})

    checked = check(report, Ledger(make_run())).report

    assert checked.not_found == ["Not found in these searches: " + entry]
