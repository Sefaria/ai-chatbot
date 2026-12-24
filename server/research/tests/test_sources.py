"""What research searches with: the searches together, the topic and dictionary tools, and the
person's choice of them."""

import asyncio
import logging

import pytest
from asgiref.sync import async_to_sync
from rest_framework.test import APIClient

from research import search, states
from research.agent import ResearchAgent, system_prompt
from research.backends.base import BackendError, Hit
from research.budget import Budget
from research.models import ResearchPreference, ResearchRun
from research.search import merge
from research.sources import SOURCES, enabled
from research.tests.helpers import OTHER_ID, STAFF_ID, make_run, token
from research.tests.sefaria_fixtures import http_error

pytestmark = pytest.mark.django_db
ALL = {"pageindex": True, "semantic": True, "topics": True, "dictionaries": True}
URL = "/api/v2/research/preferences"
MEANING = {"results": [{"ref": "Berakhot 2a:1", "text": "<b>From when</b> is it said"}]}


class Words:
    """A library whose word search answers as the test sets it."""

    def __init__(self, answer=()):
        self.answer, self.calls = answer, []

    async def find(self, query, *, book="", limit=10):
        self.calls.append((query, book, limit))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return await self.answer() if callable(self.answer) else list(self.answer)


def agent_for(backend=None, sources=(), **fields):
    run = make_run(search_sources=list(sources), status="running", **fields)
    return ResearchAgent(run, backend or Words(), None, Budget(run))


def call(agent, name, **data):
    tool = next(t for t in agent.tools() if t.name == name)
    return async_to_sync(tool.run)(data)


def events(agent):
    return [(e.type, e.args) for e in agent.run.events.all()]


# --- One list from two searches ---


def test_places_are_ordered_by_reciprocal_rank_and_listed_once():
    words = [Hit("Genesis 1:1", "w1"), Hit("Berakhot 2a:3", "w2"), Hit("Exodus 2:2", "w3")]
    meaning = [Hit("Berakhot.2a.3", "m1"), Hit("Berakhot 2a", "m2"), Hit("Ruth 1:1", "m3")]

    merged = merge([("words", words), ("meaning", meaning)])

    assert [(hit.ref, names) for hit, names in merged] == [
        ("Berakhot 2a:3", ["words", "meaning"]),  # second in one and first in the other
        ("Genesis 1:1", ["words"]),  # a tie goes to the first search
        ("Berakhot 2a", ["meaning"]),  # a passage beside its segment stays
        ("Exodus 2:2", ["words"]),
        ("Ruth 1:1", ["meaning"]),
    ]


def test_a_place_found_twice_by_one_search_counts_once():
    hits = [Hit("Genesis 1:1", "a"), Hit("Genesis_1.1", "b"), Hit("Ruth 1:1", "c")]

    assert [h.ref for h, _ in merge([("meaning", hits)])] == ["Genesis 1:1", "Ruth 1:1"]


def test_a_summary_gives_way_to_the_words_and_the_list_is_capped():
    summary = [Hit("Ruth 1:1", "(summary) about it")]
    many = [Hit(f"Genesis 1:{n}", "x") for n in range(1, 30)]

    merged = merge([("words", summary + many), ("meaning", [Hit("Ruth 1:1", "the words")])])

    assert len(merged) == search.MAX_FOUND
    assert merged[0][0] == Hit("Ruth 1:1", "the words")


def test_find_asks_both_searches_at_once(sefaria_tools):
    started = []

    async def both(name, answer):
        started.append(name)
        async with asyncio.timeout(2):
            while len(started) < 2:
                await asyncio.sleep(0.01)
        return answer

    words = Words(lambda: both("words", [Hit("Genesis 1:1", "In the beginning")]))
    sefaria_tools.meaning = lambda: both("meaning", MEANING)
    agent = agent_for(words, sefaria_base_url="https://www.sefaria.org.il")

    reply = call(agent, "find", query="evening Shema")

    assert not reply.is_error
    assert "Genesis 1:1 [words]: In the beginning" in reply.text
    assert "Berakhot 2a:1 [meaning]: From when is it said" in reply.text
    assert sefaria_tools.asked("semantic_search") == [
        (
            "https://www.sefaria.org.il/api/knn-search",
            {"query": "evening Shema", "result_limit": 15, "include_linked_refs": False},
        )
    ]
    assert sefaria_tools.base_urls == ["https://www.sefaria.org.il"]
    assert [(t, a["query"]) for t, a in events(agent)] == [("search", "evening Shema")]
    assert agent.run.tool_calls == 1


def test_long_snippets_are_cut():
    agent = agent_for(Words([Hit("Genesis 1:1", "word " * 500)]))

    line = call(agent, "find", query="q").text.splitlines()[1]

    assert len(line) < search.MAX_SNIPPET_CHARS + 50 and line.endswith("...")


async def _hang():
    await asyncio.sleep(30)


@pytest.mark.parametrize(
    "failure",
    [_hang, 401, 404, {"odd": 1}, RuntimeError("no")],
    ids=["slow", "no key", "404", "another shape", "error"],
)
def test_search_by_meaning_failing_leaves_the_word_search(sefaria_tools, monkeypatch, failure):
    monkeypatch.setattr(search, "MEANING_SECONDS", 0.05)
    monkeypatch.setattr(search, "RETRY_PAUSE", 0)
    sefaria_tools.meaning = failure
    agent = agent_for(Words([Hit("Genesis 1:1", "In the beginning")]))

    reply = call(agent, "find", query="q")

    assert not reply.is_error
    assert "Genesis 1:1 [words]" in reply.text
    assert "The search by meaning did not answer this time." in reply.text
    assert [type_ for type_, _ in events(agent)] == ["search"]


@pytest.mark.parametrize("failure", [_hang, BackendError("down")], ids=["slow", "error"])
def test_the_word_search_failing_leaves_search_by_meaning(sefaria_tools, monkeypatch, failure):
    monkeypatch.setattr(search, "SEARCH_SECONDS", 0.05)
    sefaria_tools.meaning = MEANING
    agent = agent_for(Words(failure))

    reply = call(agent, "find", query="q")

    assert not reply.is_error
    assert "Berakhot 2a:1 [meaning]" in reply.text
    assert "The search by words did not answer this time." in reply.text


def test_all_searches_failing_is_an_error_and_is_not_logged_with_the_query(
    sefaria_tools, caplog, monkeypatch
):
    sefaria_tools.meaning = 401
    agent = agent_for(Words(BackendError("down")))

    monkeypatch.setattr(logging.getLogger("chat"), "propagate", True)  # for caplog
    with caplog.at_level(logging.WARNING, "chat.research"):
        reply = call(agent, "find", query="a private question")

    assert reply.is_error and "could not answer" in reply.text
    assert events(agent)[-1] == ("failed", {"type": "search"})
    assert "401" in caplog.text and "private" not in caplog.text


def test_a_book_holds_both_searches(sefaria_tools):
    words = Words([])
    agent = agent_for(words)

    reply = call(agent, "find", query="q", book="Berakhot")

    assert words.calls == [("q", "Berakhot", 25)]
    assert sefaria_tools.asked("semantic_search")[0][1]["filters"] == {"index_title": "Berakhot"}
    assert "does not cover every book" in reply.text


@pytest.mark.parametrize("category", ["Tanakh/Torah", "Talmud", "Jewish Thought"])
def test_a_category_is_left_to_the_word_search(sefaria_tools, category):
    agent = agent_for(Words([]))

    reply = call(agent, "find", query="q", book=category)

    assert not sefaria_tools.calls
    assert f"only the word search looked in {category}" in reply.text


def test_without_the_word_search_a_category_is_not_applied_and_said_so(sefaria_tools):
    words = Words([])
    agent = agent_for(words, ["semantic"])

    reply = call(agent, "find", query="q", book="Tanakh/Torah")

    assert not words.calls
    assert "filters" not in sefaria_tools.asked("semantic_search")[0][1]
    assert "searched the whole library" in reply.text


# --- Switched off ---


def test_what_is_switched_off_is_neither_called_nor_offered_nor_named(sefaria_tools):
    words = Words([Hit("Genesis 1:1", "x")])
    agent = agent_for(words, ["pageindex"])

    names = [t.name for t in agent.tools()]
    reply = call(agent, "find", query="q")

    assert "topic" not in names and "dictionary" not in names
    assert "[words]" in reply.text and not sefaria_tools.calls
    said = system_prompt(agent.sources) + str([t.description for t in agent.tools()])
    for absent in ("meaning of the", "by meaning", "topic gives", "dictionary"):
        assert absent not in said


def test_without_the_word_search_the_library_is_still_read_from_the_backend(sefaria_tools):
    words = Words()
    agent = agent_for(words, ["semantic"])

    assert not call(agent, "find", query="q").is_error
    assert not words.calls
    assert "browse" in [t.name for t in agent.tools()]


def test_the_prompt_names_what_is_on():
    prompt = system_prompt(SOURCES)

    for said in ("search by meaning", "topic gives", "dictionary gives", "in the same turn"):
        assert said in prompt
    assert "<!--" not in prompt and "<!--" not in system_prompt(("pageindex",))


def test_only_the_research_tools_may_run_beside_each_other():
    tools = {t.name: t.read_only for t in agent_for().tools()}

    assert [name for name, read_only in tools.items() if not read_only] == [
        "note",
        "review",
        "submit_report",
        "correct_report",
    ]


# --- Topic and dictionary ---


def test_a_topic_gives_its_description_and_main_refs(sefaria_tools):
    links = [{"ref": f"Genesis 1:{n}", "order": {"pr": n}} for n in range(1, 40)]
    links.append({"ref": "Ruth 1:1", "order": {"curatedPrimacy": {"en": 5}}})
    links.append({"ref": "Sheet 7", "is_sheet": True, "order": {"pr": 99}})
    sefaria_tools.topics = [{"title": "Repentance", "slug": "teshuvah"}]
    sefaria_tools.topic_page = {
        "primaryTitle": {"en": "Repentance", "he": "תשובה"},
        "description": {"en": "A [return](https://www.sefaria.org/Joel.2.13) " + "word " * 400},
        "refs": {"about": {"refs": links}},
    }
    agent = agent_for()

    reply = call(agent, "topic", query="repentance")

    assert "Topic: Repentance (תשובה)" in reply.text
    assert "never to be quoted: A return word" in reply.text and "https" not in reply.text
    refs = reply.text.split("Main refs to read: ")[1].split("; ")
    assert refs[:2] == ["Ruth 1:1", "Genesis 1:39"] and len(refs) == search.MAX_TOPIC_REFS
    assert len(reply.text) < 1500
    assert sefaria_tools.asked("get_json") == [("api/v2/topics/teshuvah", {"with_refs": "1"})]
    assert [(t, a["title"], a["he"]) for t, a in events(agent)] == [
        ("browse", "Repentance", "תשובה")
    ]
    assert agent.run.tool_calls == 1 and not agent.ledger.opened()


def test_no_topic_is_said_and_shows_no_step(sefaria_tools):
    agent = agent_for()

    assert call(agent, "topic", query="zzz").text == "No topic matches these words."
    assert events(agent) == []
    assert [pool for _, pool in sefaria_tools.asked("search_topics")] == ["library", None]


def test_the_dictionaries_give_a_few_short_entries(sefaria_tools):
    entry = {"ref": "BDB, x", "headword": "x", "lexicon_name": "BDB Dictionary", "text": "a " * 900}
    sefaria_tools.entries = [entry] * 20
    agent = agent_for()

    reply = call(agent, "dictionary", word="חסד")

    lines = reply.text.splitlines()[1:]
    assert len(lines) == search.MAX_ENTRIES
    assert all(len(line) < search.MAX_ENTRY_CHARS + 60 for line in lines)
    assert [(t, a["query"]) for t, a in events(agent)] == [("search", "חסד")]


@pytest.mark.parametrize("name,step", [("topic", "browse"), ("dictionary", "search")])
def test_a_tool_that_fails_is_an_event_the_widget_knows(sefaria_tools, name, step):
    sefaria_tools.topics = sefaria_tools.entries = http_error(500, {})
    agent = agent_for()

    data = {"query": "q"} if name == "topic" else {"word": "q"}

    assert call(agent, name, **data).is_error
    assert events(agent)[-1] == ("failed", {"type": step})


# --- The person's choice ---


def post(user=STAFF_ID, **body):
    if user:
        body["userId"] = token(user)
    return APIClient().post(URL, body, format="json")


def test_by_default_everything_is_on(research_on):
    assert post().json() == {"sources": ALL}
    assert not ResearchPreference.objects.exists()


def test_a_choice_is_saved_and_given_back(research_on):
    chosen = {"sources": {**ALL, "pageindex": False, "topics": False}}

    assert post(sources=["dictionaries", "semantic", "semantic"]).json() == chosen
    assert post().json() == chosen
    assert ResearchPreference.objects.get().sources == ["semantic", "dictionaries"]
    capability = APIClient().post("/api/v2/research/capability", {"userId": token()}, format="json")
    assert capability.json()["sources"] == chosen["sources"]
    assert post(sources=list(SOURCES)).json() == {"sources": ALL}
    assert ResearchPreference.objects.count() == 1


@pytest.mark.parametrize(
    "sources", [[], ["topics", "dictionaries"], ["semantic", "web"], "semantic", None, [1]]
)
def test_a_bad_choice_is_refused(research_on, sources):
    response = post(sources=sources)

    assert (response.status_code, response.json()["error"]) == (400, "Invalid request")
    assert not ResearchPreference.objects.exists()


def test_each_person_has_their_own_choice(research_on):
    research_on.DEEP_RESEARCH_MODE = "all"
    post(sources=["semantic"])

    assert post(user=OTHER_ID).json() == {"sources": ALL}


def test_a_choice_stored_under_the_sefaria_id_is_found(research_on):
    ResearchPreference.objects.create(user_id=STAFF_ID, sources=["semantic"])

    assert post().json()["sources"]["pageindex"] is False


def test_preferences_are_for_those_who_may_research(research_on):
    assert post(user=OTHER_ID).status_code == 404
    research_on.DEEP_RESEARCH_MODE = "off"
    assert post().status_code == 404


def test_a_run_keeps_the_choice_it_was_started_with(research_on):
    run = make_run(status="plan_ready", plan=["a", "b", "c"])
    post(sources=["semantic", "topics"])
    assert ResearchRun.objects.get().search_sources == []

    response = APIClient().post(
        f"/api/v2/research/runs/{run.id}/start", {"userId": token()}, format="json"
    )
    post(sources=["pageindex"])

    assert response.status_code == 200 and "sources" not in response.json()
    assert ResearchRun.objects.get().search_sources == ["semantic", "topics"]


def test_an_old_row_searches_with_everything():
    assert enabled([]) == enabled(None) == SOURCES
    assert {"topic", "dictionary"} <= {t.name for t in agent_for().tools()}


def test_deleting_a_conversations_research_leaves_the_choice():
    ResearchPreference.objects.create(user_id="user-1001", sources=["semantic"])
    run = make_run()

    states.discard(run.pk)

    assert ResearchPreference.objects.get().sources == ["semantic"]
