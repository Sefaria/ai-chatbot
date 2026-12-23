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
    assert "בשפה של ספר עיון נגיש" in said("he")
    assert "בשפה של ספר עיון נגיש" not in said("en")


def test_the_research_prompt_has_the_practice_part():
    text = said("en")

    assert "## Practice today" in text
    assert "Sephardi, Ashkenazi and Yemenite" in text
    assert "do not ask" in text
    assert "No single survey work stands for all views" in text
    assert "what appears here is as reported there" in text
    assert "not found in this research" in text


def test_the_list_of_absent_works_loads_into_the_prompt():
    works = json.loads(PATH.read_text(encoding="utf-8"))

    assert absent_works() == works
    assert {"Yabia Omer", "Igrot Moshe", "Minchat Shlomo"} <= {w["en"] for w in works}
    for work in works:
        assert work["en"] in said("en") and work["he"] in said("en")


def test_the_plan_has_a_line_for_today():
    text = " ".join(PLAN_PROMPT.read_text(encoding="utf-8").split())

    assert "one step is for recent authorities and customs" in text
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

    assert checked.not_found == ["Not found in these searches: Meshiv Davar."]


def not_found(entry: str, language: str = "en") -> str:
    report = parse({"title": "T", "short_answer": [], "findings": [], "not_found": [entry]})
    return check(report, Ledger(make_run(language=language))).report.not_found[0]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "language, entry",
    [
        ("en", "Not in Sefaria's library: Igrot Moshe, Yabia Omer and Minchat Shlomo."),
        ("en", "Not in Sefaria's library: Igrot Moshe; what appears here is as reported by X."),
        ("en", "Not in Sefaria's library: Maamar Mordechai (R. Mordechai Eliyahu)."),
        ("he", "אינו בספריית ספריא: שו״ת יביע אומר ואגרות משה. המובא כאן הוא כפי שמביא X."),
    ],
)
def test_listed_works_named_after_the_prefix_stay_as_written(language, entry):
    assert not_found(entry, language) == entry


@pytest.mark.django_db
@pytest.mark.parametrize(
    "entry, left",
    [
        (
            "Not in Sefaria's library: Meshiv Davar is unavailable; compare Igrot Moshe.",
            "Meshiv Davar is unavailable; compare Igrot Moshe.",
        ),
        (
            "Not in Sefaria's library: Igrot Moshe and Meshiv Davar.",
            "Igrot Moshe and Meshiv Davar.",
        ),
        (
            "Not in Sefaria's library: Igrot Moshe, Meshiv Davar.",
            "Igrot Moshe, Meshiv Davar.",
        ),
        (
            "Meshiv Davar is not in Sefaria's library.",
            "Meshiv Davar is not found in this research.",
        ),
    ],
)
def test_an_unlisted_work_is_never_said_to_be_absent(entry, left):
    assert not_found(entry) == "Not found in these searches: " + left


@pytest.mark.django_db
def test_a_second_claim_after_a_listed_work_is_not_kept():
    entry = "Not in Sefaria's library: Igrot Moshe. Meshiv Davar is not in the library."

    assert not_found(entry) == (
        "Not in Sefaria's library: Igrot Moshe. Meshiv Davar is not found in this research."
    )


@pytest.mark.parametrize(
    "rule",
    [
        "and no more weakly: keep its limits and reservations",
        "hedge or humility stays as attribution",
        'say whose time, never "today"',
        "is not carried to another unless a source carries it",
        "קשרו בין פריטים רק בקשר שהמקורות עצמם מראים",
    ],
)
def test_the_voice_does_not_change_what_a_source_means(rule):
    assert rule in said("he")


def test_the_examples_are_on_another_subject_and_only_style():
    examples = said("he").split("Examples of style only, never sources")[1].split("## Practice")[0]

    assert "סוכה" in examples and "לדעתו" in examples
    for copied in ("הציבור", "שכר", 'תשב"ץ', 'הרמב"ם'):
        assert copied not in examples


@pytest.mark.parametrize(
    "rule",
    [
        'Unseemly is not forbidden, a custom is not a law, "where that is the custom" stays',
        "An item is a full sentence with its claim, never only a lead-in to a quote with a colon",
        'A recent author\'s "today" is today',
        'An earlier author\'s "now"',
        "tentative reasoning is not a separate side in a dispute",
    ],
)
def test_the_voice_keeps_the_force_of_a_passage_and_whole_items(rule):
    assert rule in said("en")
