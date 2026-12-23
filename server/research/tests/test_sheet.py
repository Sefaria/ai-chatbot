"""A source sheet from a report: an unlisted draft of its headings and sources."""

import json
import threading
import time
from urllib.parse import unquote

import pytest
from django.db import connection
from rest_framework.test import APIClient

from chat.V2.agent.sefaria_client import SefariaClient
from research import states
from research.models import ResearchRun
from research.tests.helpers import OTHER_ID, STAFF_ID, make_run, token
from research.tests.sefaria_fixtures import http_error

pytestmark = pytest.mark.django_db
S = ResearchRun.Status
SHEETS = "https://www.sefaria.org/sheets/"


class Sefaria:
    """What the fake client answers, and what it was asked."""

    def __init__(self):
        self.posts = []  # (payload, headers)
        self.asked = []  # refs
        self.texts = {}  # ref -> answer or exception, instead of the words of that ref
        self.answer = {"id": 613}
        self.slow = 0

    @property
    def sheet(self) -> dict:
        return self.posts[-1][0]


@pytest.fixture
def sefaria(monkeypatch, research_on):
    fake = Sefaria()

    class Client(SefariaClient):
        async def _get_json(self, endpoint, params=None, headers=None):
            ref = unquote(endpoint.removeprefix("api/v3/texts/"))
            fake.asked.append(ref)
            answer = fake.texts.get(ref)
            if isinstance(answer, BaseException):
                raise answer
            return answer or {
                "ref": ref,
                "versions": [
                    {"text": f"עברית {ref}", "languageFamilyName": "hebrew"},
                    {"text": f"English of {ref}", "languageFamilyName": "english"},
                ],
            }

        async def _post_form_json(self, endpoint, data, headers=None):
            assert endpoint == "api/sheets/"
            time.sleep(fake.slow)
            fake.posts.append((json.loads(data["json"]), headers))
            return fake.answer

    monkeypatch.setattr("research.sheet.SefariaClient", Client)
    return fake


def claim(*refs):
    return {"kind": "claim", "text": "A CLAIM of the assistant", "refs": list(refs)}


def quote(ref):
    return {"kind": "quote", "text": "QUOTED words", "ref": ref, "translation": "OWN translation"}


def report(**fields) -> dict:
    refs = ["Genesis 1:1", "Ruth 1:1", "Exodus 2:2", "Berakhot 2a:1"]
    return {
        "title": "The <evening> Shema",
        "lang": "en",
        "short_answer": [claim("Genesis 1:1", "Ruth 1:1")],
        "findings": [
            {"heading": "The <time>", "items": [quote("Berakhot 2a:1"), claim("Genesis 1:1")]},
            {"heading": "Nothing new", "items": [claim("Berakhot.2a.1")]},
        ],
        "disagreements": [
            {
                "topic": "How late",
                "positions": [
                    {"holder": "H", "text": "A POSITION", "refs": ["Exodus 2:2"]},
                    {"holder": "I", "text": "A POSITION", "refs": ["Genesis 1:1"]},
                ],
            }
        ],
        "not_found": ["NOT found"],
        "sources": [{"ref": ref, "he": f"he {ref}"} for ref in refs],
        **fields,
    }


def done(**fields) -> ResearchRun:
    return make_run(**{"status": S.DONE, "report": report(), **fields})


def make_sheet(run, user=STAFF_ID):
    url = f"/api/v2/research/runs/{run.pk}/sheet"
    return APIClient().post(url, {"userId": token(user)}, format="json")


def outline(sheet) -> list:
    return [source.get("ref") or source["outsideText"] for source in sheet["sources"]]


def test_the_sheet_holds_the_headings_and_each_source_once(sefaria):
    response = make_sheet(done())

    assert response.json() == {"url": f"{SHEETS}613", "skipped": 0}
    assert outline(sefaria.sheet) == [
        "Short answer",
        "Ruth 1:1",  # the short answer's other source is under a heading below
        "The &lt;time&gt;",
        "Berakhot 2a:1",
        "Genesis 1:1",
        "How late",
        "Exodus 2:2",
    ]
    source = sefaria.sheet["sources"][3]
    assert source["heRef"] == "he Berakhot 2a:1"
    assert source["text"] == {
        "en": "<p>English of Berakhot 2a:1</p>",
        "he": "<p>עברית Berakhot 2a:1</p>",
    }
    said = json.dumps(sefaria.sheet, ensure_ascii=False)
    for prose in ("CLAIM", "QUOTED", "OWN translation", "POSITION", "NOT found"):
        assert prose not in said


def test_it_is_an_unlisted_draft_that_says_who_collected_it(sefaria):
    make_sheet(done(question="How late\nmay one say <it>?"))

    sheet = sefaria.sheet
    assert sheet["status"] == "unlisted"
    assert sheet["title"] == "The evening Shema"
    assert sheet["summary"] == (
        "Sources on the question: How late may one say it? "
        "Collected by Sefaria's Library Assistant (AI)."
    )
    assert sefaria.posts[0][1]["X-Session-ID"]


def test_a_hebrew_report_gets_a_hebrew_summary(sefaria):
    make_sheet(done(language="he", question="עד מתי?", report=report(lang="he")))

    assert "עד מתי? נאספו על ידי עוזר הספרייה של ספריא" in sefaria.sheet["summary"]
    assert outline(sefaria.sheet)[0] == "תשובה קצרה"


def test_a_report_with_sources_only_puts_them_under_sources(sefaria):
    make_sheet(done(report=report(short_answer=[], findings=[], disagreements=[])))

    assert outline(sefaria.sheet)[:2] == ["Sources", "Genesis 1:1"]


def test_a_second_click_gives_the_same_sheet(sefaria):
    run = done()
    first = make_sheet(run).json()

    assert make_sheet(run).json() == first
    assert len(sefaria.posts) == 1
    assert ResearchRun.objects.get(pk=run.pk).report["sheet"]["id"] == 613


@pytest.mark.parametrize("answer", [http_error(404, {}), {"error": "Could not find ref"}])
def test_a_ref_that_does_not_resolve_is_left_out_and_counted(sefaria, answer):
    sefaria.texts["Exodus 2:2"] = answer

    assert make_sheet(done()).json()["skipped"] == 1
    assert "Exodus 2:2" not in outline(sefaria.sheet)
    assert "How late" not in outline(sefaria.sheet)  # nothing left under it


@pytest.mark.parametrize("answer", [http_error(500, {}), http_error(429, {}), TimeoutError()])
def test_a_library_that_does_not_answer_makes_no_sheet(sefaria, answer):
    sefaria.texts["Exodus 2:2"] = answer

    response = make_sheet(done())

    assert (response.status_code, response.json()) == (502, {"error": "sheet_failed"})
    assert not sefaria.posts


def test_an_error_in_a_200_answer_is_a_failure_and_can_be_tried_again(sefaria):
    run = done()
    sefaria.answer = {"error": "You must be logged in"}

    assert make_sheet(run).status_code == 502
    assert "sheet" not in ResearchRun.objects.get(pk=run.pk).report

    sefaria.answer = {"id": 7}
    assert make_sheet(run).json()["url"] == f"{SHEETS}7"


def test_only_the_owner_makes_the_sheet(sefaria, research_on):
    research_on.DEEP_RESEARCH_MODE = "all"

    assert make_sheet(done(), OTHER_ID).status_code == 404
    assert not sefaria.asked and not sefaria.posts


def test_a_run_without_a_report_or_without_sources_has_no_sheet(sefaria):
    empty = report(sources=[], short_answer=[], findings=[], disagreements=[])

    for run in (make_run(status=S.RUNNING), done(report=empty)):
        assert make_sheet(run).status_code == 409
    assert not sefaria.posts


def test_a_deleted_research_has_no_sheet(sefaria):
    run = done()
    states.discard(run.pk)

    assert make_sheet(run).status_code == 404


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="needs row locks")
def test_two_clicks_at_once_make_one_sheet(sefaria):
    sefaria.slow = 0.5
    run, answers = done(), []

    def click():
        try:
            answers.append(make_sheet(run).json())
        finally:
            connection.close()

    clicks = [threading.Thread(target=click) for _ in range(2)]
    for thread in clicks:
        thread.start()
    for thread in clicks:
        thread.join(timeout=20)

    assert len(sefaria.posts) == 1
    assert answers == [{"url": f"{SHEETS}613", "skipped": 0}] * 2
