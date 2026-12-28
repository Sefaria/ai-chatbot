"""What the events hold, so that the whole research can be drawn as a map."""

import pytest
from rest_framework.test import APIClient

from research.agent import add_event, complete_event, system_prompt
from research.backends.base import Entry, Hit, Link, Listing, Passage, Segment, Version
from research.models import ResearchEvent
from research.sources import SOURCES
from research.tests.helpers import make_run, token
from research.tests.sefaria_fixtures import http_error
from research.tests.test_sources import MEANING, Words, agent_for, call, events

pytestmark = pytest.mark.django_db


def passage(ref, he, segments) -> Passage:
    lines = [Segment(segment, "words") for segment in segments]
    return Passage(ref, he, [Version("", "he", "rtl", lines)], len(lines))


class Library(Words):
    """Word search as the test sets it, with a book to browse, passages and links."""

    passages = {
        "Berakhot 2a": passage("Berakhot 2a", "ברכות ב׳ א", ["Berakhot 2a:1", "Berakhot 2a:2"]),
        "Genesis 1:1": passage("Genesis 1:1", "בראשית א׳:א׳", ["Genesis 1:1"]),
        "Ruth 1:1": passage("Ruth 1:1", "רות א׳:א׳", ["Ruth 1:1"]),
        "Exodus 2:2": passage("Exodus 2:2", "שמות ב׳:ב׳", ["Exodus 2:2"]),
    }

    async def read(self, ref):
        return self.passages[ref]

    async def browse(self, path=""):
        return Listing("Ruth", "רות", [Entry("Ruth 1:1", "", "רות א׳:א׳")], is_book=True)

    async def links(self, ref, work=""):
        return [Link("Exodus 2:2", "Tanakh")]


def args(agent, type_="search", index=-1) -> dict:
    return [a for t, a in events(agent) if t == type_][index]


# --- Searches ---


def test_a_search_says_what_ran_how_many_each_gave_and_the_top_places(sefaria_tools):
    sefaria_tools.meaning = MEANING
    words = [Hit(f"Genesis 1:{n}", "result text") for n in range(1, 11)]
    agent = agent_for(Library(words))

    call(agent, "find", query="evening Shema")

    said = args(agent)
    assert said["query"] == "evening Shema"
    assert said["searches"] == [
        {"name": "words", "engine": "pageindex", "hits": 10},
        {"name": "meaning", "hits": 1},
    ]
    assert len(said["results"]) == 8
    assert said["results"][:2] == [
        {"ref": "Genesis 1:1", "by": ["words"]},
        {"ref": "Berakhot 2a:1", "by": ["meaning"]},
    ]
    assert "result text" not in str(said) and "From when" not in str(said)
    assert said["doneSeq"] == 1 and "in" not in said


def test_the_event_is_there_before_the_search_runs(sefaria_tools):
    agent = agent_for(Library())
    seen = []

    async def look():
        seen.extend([e async for e in ResearchEvent.objects.values_list("args", flat=True)])
        return []

    agent.backend.answer = look
    call(agent, "find", query="q")

    assert seen == [
        {
            "query": "q",
            "searches": [{"name": "words", "engine": "pageindex"}, {"name": "meaning"}],
        }
    ]


def test_a_search_held_to_a_book_names_it(sefaria_tools):
    agent = agent_for(Library())
    call(agent, "browse", path="Ruth")

    call(agent, "find", query="q", book="Ruth")

    assert args(agent)["in"] == {"en": "Ruth", "he": "רות", "kind": "book"}


def test_a_category_search_says_meaning_looked_everywhere(sefaria_tools):
    agent = agent_for(Library(), sources=["semantic"])

    call(agent, "find", query="q", book="Halakhah/Modern")

    assert args(agent)["in"] == {"en": "Halakhah/Modern", "kind": "category"}
    assert args(agent)["searches"] == [{"name": "meaning", "everywhere": True, "hits": 0}]


@pytest.mark.parametrize("error, how", [(TimeoutError(), "slow"), (http_error(500, {}), "failed")])
def test_a_search_that_did_not_answer_is_named(sefaria_tools, error, how):
    sefaria_tools.meaning = error
    agent = agent_for(Library([Hit("Genesis 1:1", "x")]))

    call(agent, "find", query="q")

    assert args(agent)["searches"][1] == {"name": "meaning", "failed": how}


def test_when_no_search_answers_the_event_is_still_completed(sefaria_tools):
    sefaria_tools.meaning = http_error(500, {})
    agent = agent_for(Library(TimeoutError()))

    assert call(agent, "find", query="q").is_error

    said = args(agent)
    assert [s["failed"] for s in said["searches"]] == ["slow", "failed"]
    assert said["results"] == [] and "doneSeq" in said
    assert events(agent)[-1] == ("failed", {"type": "search"})


def test_a_dictionary_lookup_gives_its_refs(sefaria_tools):
    sefaria_tools.entries = [{"ref": "BDB, x", "headword": "x", "text": "meaning of x"}]
    agent = agent_for()

    call(agent, "dictionary", word="חסד")

    said = args(agent)
    assert said["searches"] == [{"name": "dictionary", "hits": 1}]
    assert said["results"] == [{"ref": "BDB, x", "by": ["dictionary"]}]
    assert "meaning of x" not in str(said)


def test_a_topic_is_a_browse_step_with_what_it_gave(sefaria_tools):
    sefaria_tools.topics = [{"title": "Repentance", "slug": "teshuvah"}]
    sefaria_tools.topic_page = {
        "primaryTitle": {"en": "Repentance", "he": "תשובה"},
        "refs": {"about": {"refs": [{"ref": "Genesis 1:1"}]}},
    }
    agent = agent_for(Library())

    call(agent, "topic", query="repentance")
    call(agent, "read", ref="Genesis 1:1")

    assert args(agent, "browse") == {
        "title": "Repentance",
        "he": "תשובה",
        "query": "repentance",
        "searches": [{"name": "topic", "hits": 1}],
        "results": [{"ref": "Genesis 1:1"}],
    }
    assert args(agent, "read")["from"] == {"seq": 1, "type": "browse"}


# --- What led to what ---


@pytest.mark.parametrize(
    "hit, read",
    [
        ("Berakhot 2a:2", "Berakhot 2a"),  # a segment inside what was read
        ("Berakhot 2a:1-2", "Berakhot 2a"),  # a range inside it
        ("Berakhot 2a", "Berakhot 2a"),
    ],
)
def test_a_read_names_the_first_search_that_found_it(sefaria_tools, hit, read):
    agent = agent_for(Library([Hit("Exodus 9:9", "x")]))
    call(agent, "find", query="nothing of it")
    agent.backend.answer = [Hit(hit, "x")]
    call(agent, "find", query="found")
    call(agent, "find", query="found again")

    call(agent, "read", ref=read)

    assert args(agent, "read")["from"] == {"seq": 2, "type": "search", "by": ["words"]}
    assert args(agent, "read")["ref"] == read


def test_a_ref_no_step_gave_was_opened_directly(sefaria_tools):
    agent = agent_for(Library([Hit("Genesis 11:1", "x"), Hit("Berakhot 2b:1", "x")]))
    call(agent, "find", query="q")

    call(agent, "read", ref="Genesis 1:1")

    assert args(agent, "read")["from"] is None


def test_browse_and_links_say_from_what_and_what_they_gave(sefaria_tools):
    agent = agent_for(Library([Hit("Genesis 1:1", "x")]))
    call(agent, "find", query="q")
    call(agent, "read", ref="Genesis 1:1")

    call(agent, "links", ref="Genesis 1:1")
    call(agent, "read", ref="Exodus 2:2")
    call(agent, "browse", path="Ruth")
    call(agent, "read", ref="Ruth 1:1")

    assert args(agent, "links") == {
        "ref": "Genesis 1:1",
        "he": "בראשית א׳:א׳",
        "from": {"seq": 1, "type": "search", "by": ["words"]},
        "hits": 1,
        "results": [{"ref": "Exodus 2:2"}],
    }
    assert args(agent, "read", 1)["from"] == {"seq": 3, "type": "links"}
    assert args(agent, "browse") == {
        "title": "Ruth",
        "he": "רות",
        "path": "Ruth",
        "from": None,
        "hits": 1,
        "results": [{"ref": "Ruth 1:1", "he": "רות א׳:א׳"}],
    }
    assert args(agent, "read", 2)["from"] == {"seq": 5, "type": "browse"}


def test_a_resumed_run_does_not_call_an_unknown_ref_direct(sefaria_tools):
    agent = agent_for(Library())
    stored = {"query": "q", "results": [{"ref": "Genesis 1:1", "by": ["words"]}]}
    add_event(agent.run.id, "search", stored)

    agent.trail.load(agent.run.id)
    call(agent, "read", ref="Genesis 1:1")
    call(agent, "read", ref="Ruth 1:1")

    assert args(agent, "read", 0)["from"] == {"seq": 1, "type": "search", "by": ["words"]}
    assert "from" not in args(agent, "read", 1)


# --- How the widget gets a completed event ---


def test_an_event_completed_after_the_widget_saw_it_comes_again(research_on):
    run = make_run(status="running")
    first = add_event(run.id, "search", {"query": "a"})
    add_event(run.id, "search", {"query": "b"})

    def after(seq):
        url = f"/api/v2/research/runs/{run.pk}"
        body = {"userId": token(), "after": seq}
        return APIClient().post(url, body, format="json").json()["events"]

    assert after(2) == []
    complete_event(run.id, first, {"query": "a", "results": []})

    assert after(2) == [
        {"seq": 1, "type": "search", "args": {"query": "a", "results": [], "doneSeq": 2}}
    ]
    assert [e["seq"] for e in after(0)] == [1, 2]
    add_event(run.id, "write")
    assert [e["seq"] for e in after(3)] == []


# --- Which line of the plan a step served ---

PLAN_LINE_TOOLS = {"find", "read", "links", "browse", "topic", "dictionary"}


def test_the_research_tools_take_an_optional_plan_line():
    tools = agent_for().tools()

    having = {t.name for t in tools if "plan_line" in t.schema["properties"]}
    assert having == PLAN_LINE_TOOLS
    for tool in tools:
        assert "plan_line" not in tool.schema["required"]


def test_each_step_keeps_the_plan_line_it_was_given(sefaria_tools):
    sefaria_tools.topics = [{"title": "Repentance", "slug": "teshuvah"}]
    sefaria_tools.topic_page = {"primaryTitle": {"en": "Repentance"}}
    agent = agent_for(Library(), plan=["a", "b"])

    call(agent, "find", query="q", plan_line=1)
    call(agent, "read", ref="Genesis 1:1", plan_line=2)
    call(agent, "links", ref="Genesis 1:1", plan_line="2")
    call(agent, "browse", path="Ruth", plan_line=1)
    call(agent, "topic", query="t", plan_line=2)
    call(agent, "dictionary", word="w", plan_line=1)

    assert [a.get("planLine") for _, a in events(agent)] == [1, 2, 2, 1, 2, 1]


@pytest.mark.parametrize("line", [None, 0, 3, -1, 1.5, True, "one", [1]])
def test_a_plan_line_that_is_not_one_is_left_out_and_the_call_runs(sefaria_tools, line):
    agent = agent_for(Library(), plan=["a", "b"])

    reply = call(agent, "read", ref="Genesis 1:1", plan_line=line)

    assert not reply.is_error
    assert "planLine" not in args(agent, "read")


def test_the_plan_line_stays_with_its_own_call(sefaria_tools):
    agent = agent_for(Library(), plan=["a", "b"])

    call(agent, "read", ref="Genesis 1:1", plan_line=1)
    call(agent, "read", ref="Ruth 1:1")

    assert "planLine" not in args(agent, "read")


def test_the_sdk_lets_any_plan_line_through():
    """The SDK refuses a call its schema does not allow, so the schema holds no type."""
    for tool in agent_for().tools():
        if plan_line := tool.schema["properties"].get("plan_line"):
            assert "type" not in plan_line


def test_the_model_is_told_the_plan_lines_by_number():
    agent = agent_for(plan=["When", "How late"])

    assert "1. When\n2. How late" in agent._task()
    assert "plan_line" in system_prompt(SOURCES)


# --- Hebrew names for places that were never opened ---


def test_a_search_names_in_hebrew_what_the_word_search_named(sefaria_tools):
    sefaria_tools.meaning = MEANING
    words = [Hit("Shabbat 137a:18", "result text", "שבת קל״ז א:י״ח"), Hit("Ruth 1:1", "x")]
    agent = agent_for(Library(words))

    reply = call(agent, "find", query="q")

    assert args(agent)["results"] == [
        {"ref": "Shabbat 137a:18", "he": "שבת קל״ז א:י״ח", "by": ["words"]},
        {"ref": "Berakhot 2a:1", "by": ["meaning"]},
        {"ref": "Ruth 1:1", "by": ["words"]},
    ]
    assert "שבת" not in reply.text  # the model reads what it read before


def test_a_links_step_names_in_hebrew_what_the_library_named(sefaria_tools):
    class Linked(Library):
        async def links(self, ref, work=""):
            return [Link("Exodus 2:2", "Tanakh", he_ref="שמות ב׳:ב׳"), Link("Ruth 1:1", "Tanakh")]

    agent = agent_for(Linked())

    reply = call(agent, "links", ref="Genesis 1:1")

    assert args(agent, "links")["results"] == [
        {"ref": "Exodus 2:2", "he": "שמות ב׳:ב׳"},
        {"ref": "Ruth 1:1"},
    ]
    assert "שמות" not in reply.text


def test_the_links_of_a_place_a_search_named_are_titled_in_hebrew(sefaria_tools):
    agent = agent_for(Library([Hit("Genesis 1:1", "x", "בראשית א׳:א׳")]))
    call(agent, "find", query="q")

    call(agent, "links", ref="Genesis 1:1")

    assert args(agent, "links")["he"] == "בראשית א׳:א׳"


def test_a_dictionary_lookup_names_its_entries_in_hebrew(sefaria_tools):
    sefaria_tools.entries = [
        {"ref": "BDB, x", "he_ref": "BDB, א", "headword": "x", "text": "meaning of x"}
    ]
    agent = agent_for()

    reply = call(agent, "dictionary", word="חסד")

    assert args(agent)["results"] == [{"ref": "BDB, x", "he": "BDB, א", "by": ["dictionary"]}]
    assert "BDB, א" not in reply.text


def test_a_read_of_a_range_is_named_in_hebrew_with_its_book_once():
    library = Library()
    he = "רות א׳:א׳-רות א׳:ג׳"
    library.passages = {"Ruth 1:1-3": passage("Ruth 1:1-3", he, ["Ruth 1:1"])}
    agent = agent_for(library)

    call(agent, "read", ref="Ruth 1:1-3")

    assert args(agent, "read")["he"] == "רות א׳:א׳-ג׳"
