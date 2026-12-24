"""How far a research goes: long passages, links by work, names, the review, and the plan."""

import asyncio
from decimal import Decimal

import pytest
from asgiref.sync import async_to_sync

from research import planner, states
from research.agent import PROMPT, ResearchAgent, system_prompt
from research.backends import base, pageindex
from research.backends.base import Hit, Link, Listing, render
from research.budget import Budget
from research.loop.base import Limits
from research.loop.claude_sdk import ClaudeSDKLoop
from research.loop.scripted import ScriptedLoop
from research.models import ResearchRun
from research.planner import PROMPT as PLAN_PROMPT
from research.planner import make_plan
from research.sources import SOURCES
from research.tests.helpers import make_run, token
from research.tests.pageindex_fixtures import TOKEN, service
from research.tests.sefaria_fixtures import backend as sefaria_backend
from research.tests.test_sources import Words, call, events
from research.tests.test_trail import Library

pytestmark = pytest.mark.django_db

GUIDE = "Guide for the Perplexed, Part 2 25"
WORKS = {"Abarbanel": 30, "Crescas": 4, "Efodi": 3, "Shem Tov": 2, "Narboni": 1}


@pytest.fixture(autouse=True)
def review_is_required(monkeypatch):
    monkeypatch.setattr(ResearchAgent, "review_required", True, raising=False)


# --- Reading ---


def test_a_read_takes_a_long_chapter_whole():
    assert base.MAX_PASSAGE_CHARS == 52_000


# --- Links ---


def _raw(work: str, number: int, kind="commentary", category="Commentary") -> dict:
    ref = f"{work} on {GUIDE}:{number}"
    return {"ref": ref, "type": kind, "category": category, "work": f"{work} on Guide", "on": GUIDE}


def _page(links, page=1, pages=1, categories=None):
    return {
        "ref": GUIDE,
        "total": len(links),
        "page": page,
        "pages": pages,
        "categories": categories or {"Commentary": len(links)},
        "links": links,
    }


@pytest.fixture
def guide():
    """A chapter with more links than one page: five commentaries, one of them much the longest."""
    links = [_raw(work, n) for work, count in WORKS.items() for n in range(1, count + 1)]
    quoting = {**_raw("Akedat", 1, "quotation", "Jewish Thought"), "work": "Akeidat Yitzchak"}
    with service(answers={}) as fake:
        both = {"Commentary": 40, "Jewish Thought": 1}
        fake.answer("get_links", {"ref": GUIDE}, _page(links[:20], 1, 3, both))
        fake.answer(
            "get_links", {"ref": GUIDE, "type": "commentary", "page": 1}, _page(links, 1, 1)
        )
        for category in both:
            found = [quoting] if category == "Jewish Thought" else links[:20]
            fake.answer("get_links", {"ref": GUIDE, "category": category}, _page(found))
        for page, found in ((1, links[:20]), (2, links[20:]), (3, [quoting])):
            fake.answer("get_links", {"ref": GUIDE, "page": page}, _page(found, page, 3, both))
        yield pageindex.PageIndexBackend(fake.url, TOKEN)


def links_of(search, **kwargs):
    async def go():
        try:
            return await search.links(GUIDE, **kwargs)
        finally:
            await search.close()

    return asyncio.run(go())


def test_the_commentaries_take_turns_and_are_counted(guide):
    found = links_of(guide)

    first = [link.ref.split(" on ")[0] for link in found[:5]]
    assert sorted(first) == sorted(WORKS)
    assert found.commentaries == WORKS
    text = render(found)
    assert (
        "Commentaries here: Abarbanel (30), Crescas (4), Efodi (3), Shem Tov (2), Narboni (1)."
        in text
    )


@pytest.mark.parametrize("work", ["Shem Tov", "Shem Tov on Guide", "shem tov on guide"])
def test_the_links_to_one_work(guide, work):
    found = links_of(guide, work=work)

    assert [link.ref for link in found] == [f"Shem Tov on {GUIDE}:{n}" for n in (1, 2)]
    assert found.commentaries == WORKS


def test_the_links_to_a_work_that_is_not_a_commentary(guide):
    assert [link.ref for link in links_of(guide, work="Akeidat Yitzchak")] == [
        f"Akedat on {GUIDE}:1"
    ]


def test_a_work_with_no_link_here_still_says_what_there_is(guide):
    text = render(links_of(guide, work="Ibn Kaspi"))

    assert "Narboni (1)" in text and "Nothing found." in text


def test_the_sefaria_backend_counts_and_filters_too():
    data = [
        {
            "sourceRef": f"{work} on {GUIDE}:{n}",
            "category": "Commentary",
            "index_title": f"{work} on Guide",
        }
        for work, count in WORKS.items()
        for n in range(1, count + 1)
    ]
    search, _ = sefaria_backend({f"api/links/{GUIDE}": data})

    assert links_of(search).commentaries == WORKS
    search, _ = sefaria_backend({f"api/links/{GUIDE}": data})
    assert [link.ref for link in links_of(search, work="Narboni")] == [f"Narboni on {GUIDE}:1"]


def test_the_links_tool_passes_the_work_on():
    asked = []

    class Counting(Library):
        async def links(self, ref, work=""):
            asked.append(work)
            return base.Links([Link("Exodus 2:2", "Commentary", "Efodi on X")], {"Efodi": 1})

    agent = ResearchAgent(make_run(status="running"), Counting(), None, None)
    agent.budget = Budget(agent.run)
    tool = next(t for t in agent.tools() if t.name == "links")

    reply = call(agent, "links", ref="Genesis 1:1", work="Efodi")

    assert asked == ["Efodi"] and "Commentaries here: Efodi (1)." in reply.text
    assert "Only the links to this work" in tool.schema["properties"]["work"]["description"]
    assert tool.schema["required"] == ["ref"]


# --- Names ---


class Nowhere(Words):
    async def resolve(self, ref):
        return None


def agent_for(backend=None, **fields):
    run = make_run(**{"status": "running", **fields})
    return ResearchAgent(run, backend or Library(), None, Budget(run))


def test_a_name_that_is_not_found_gets_suggestions(sefaria_tools):
    keys = ["Pirkei Avot", "Rambam on Pirkei Avot", "a", "b", "c", "d"]
    sefaria_tools.names = {
        "completion_objects": [{"type": "Topic", "key": "rambam"}]
        + [{"type": "ref", "key": key} for key in keys]
    }

    reply = call(agent_for(Nowhere()), "resolve", ref="Rambam on Avot")

    assert reply.text.startswith("There is no such ref.")
    assert "Pirkei Avot; Rambam on Pirkei Avot; a; b; c" in reply.text
    assert "d" not in reply.text.split("; ")


def test_suggestions_that_do_not_come_are_left_out(sefaria_tools):
    sefaria_tools.names = RuntimeError("down")

    reply = call(agent_for(Nowhere()), "resolve", ref="Rambam on Avot")

    assert (reply.text, reply.is_error) == ("There is no such ref.", False)


# --- The review ---

CLAIM = {"kind": "claim", "text": "The verse says so.", "refs": ["Genesis 1:1"]}
REPORT = {"title": "T", "short_answer": [CLAIM], "findings": [{"heading": "H", "items": [CLAIM]}]}
LOOK = {"lines": [{"plan_line": 1, "established": "x", "open": ""}], "not_looked_for": []}
PLAN = ["What he says\n- where?\n- why?", "Who disputes it\n- who?\n- how?"]


def test_the_report_waits_for_one_review():
    agent = agent_for(plan=PLAN)
    call(agent, "read", ref="Genesis 1:1")

    first = call(agent, "submit_report", **REPORT)
    second = call(agent, "submit_report", **REPORT)

    assert first.is_error and "Your report is kept" in first.text
    assert not second.is_error
    assert [t for t, _ in events(agent)].count("check") == 1


def test_a_reviewed_report_is_taken_at_once():
    agent = agent_for(plan=PLAN)
    call(agent, "read", ref="Genesis 1:1")
    call(agent, "review", **LOOK)

    assert not call(agent, "submit_report", **REPORT).is_error


def test_a_report_sent_before_the_review_is_not_lost():
    agent = agent_for(plan=PLAN)
    call(agent, "read", ref="Genesis 1:1")

    call(agent, "submit_report", **REPORT)

    assert agent.draft.findings[0].heading == "H" and agent.report is None


@pytest.mark.parametrize("fields", [{"limit_tool_calls": 0}, {"limit_seconds": 0}])
def test_at_a_limit_no_review_is_asked_for(fields):
    agent = agent_for(plan=PLAN, **fields)

    assert "review" not in call(agent, "submit_report", **REPORT).text


def test_the_review_counts_what_was_opened_for_each_line():
    agent = agent_for(plan=PLAN)
    call(agent, "read", ref="Genesis 1:1", plan_line=1)
    call(agent, "read", ref="Exodus 2:2", plan_line=1)
    call(agent, "read", ref="Exodus 2:2", plan_line=1)
    call(agent, "links", ref="Genesis 1:1", plan_line=1)
    call(agent, "read", ref="Ruth 1:1")
    before = (agent.run.tool_calls, len(events(agent)))

    reply = call(agent, "review", **LOOK)

    assert reply.text.startswith("Opened for each line of the plan:\n")
    assert "1. What he says: 2 passages, links looked up 1 time.\n" in reply.text
    assert "2. Who disputes it: 0 passages, links looked up 0 times.\n" in reply.text
    assert "Opened with no plan_line: 1." in reply.text
    assert reply.text.endswith("When you judge the question covered, call submit_report.")
    assert (agent.run.tool_calls, len(events(agent))) == before


def test_the_review_asks_for_no_number_of_anything():
    agent = agent_for(plan=PLAN)

    reply = call(agent, "review", **LOOK)

    assert "Thin" not in reply.text and "at least" not in reply.text


def test_at_a_limit_the_review_says_to_submit():
    agent = agent_for(plan=PLAN, limit_tool_calls=0)

    assert call(agent, "review", **LOOK).text.endswith("Submit the report.")


def test_a_review_of_the_wrong_shape_still_counts():
    agent = agent_for(plan=PLAN)

    assert not call(agent, "review", lines="all", objections=None).is_error
    assert not call(
        agent, "submit_report", **{**REPORT, "short_answer": [], "findings": []}
    ).is_error


def test_the_research_is_given_the_report_that_was_approved_and_the_steps_points():
    agent = agent_for(plan=PLAN, plan_report="a comparison\nwhat was not found")

    task = agent._task()

    assert "<approved_plan>\n1. What he says\n   - where?\n   - why?\n2. Who disputes it" in task
    assert "would contain:\n- a comparison\n- what was not found\n</report_outline>" in task
    assert "report_outline" not in agent_for(plan=PLAN)._task()


# --- Effort, time and output ---


def test_the_defaults_for_depth():
    from chatbot_server import model_defaults, settings

    assert model_defaults.RESEARCH_EFFORT == "high"
    assert settings.DEEP_RESEARCH_MAX_SECONDS == 5400
    assert settings.DEEP_RESEARCH_MAX_TOOL_CALLS == 600
    assert settings.DEEP_RESEARCH_MAX_COST_USD == 12
    assert settings.DEEP_RESEARCH_REPORT_RESERVE_SECONDS == 900
    assert settings.DEEP_RESEARCH_REPORT_RESERVE_USD == 3
    assert settings.DEEP_RESEARCH_PLAN_SECONDS == 150
    assert settings.DEEP_RESEARCH_USUAL_MINUTES == (10, 40)
    assert settings.DEEP_RESEARCH_SITE_COST_PER_DAY_USD == 90


@pytest.mark.parametrize("asked, used", [("", "high"), ("medium", "medium")])
def test_each_loop_has_its_effort_and_room_to_write(tmp_path, settings, asked, used):
    settings.DEEP_RESEARCH_EFFORT = "high"
    limits = Limits(3, Decimal("1"), effort=asked)

    options = ClaudeSDKLoop("claude-sonnet-5-6").options("S.", [], limits, tmp_path)

    assert options.effort == used
    assert options.env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "128000"


def test_a_research_is_shortened_only_near_the_models_whole_window(tmp_path):
    env = ClaudeSDKLoop("claude-opus-5-6").options("S.", [], Limits(3, Decimal("1")), tmp_path).env

    window = int(env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"])
    # The CLI shortens about 33K under the window; a whole turn must still fit after that
    assert 800_000 < window - 33_000 <= 1_000_000 - int(env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"])
    assert not {"DISABLE_AUTO_COMPACT", "DISABLE_COMPACT"} & set(env)


# --- The prompts ---


def said(language="en") -> str:
    return " ".join(system_prompt(SOURCES, language).split())


@pytest.mark.parametrize(
    "rule",
    [
        "The person asked for deep research",
        "There is ample room",
        "where the research starts, not its edge",
        "a message without a tool call ends the work",
        "come at the question from several sides",
        "Hidden or radical meaning",
        "Questions about a book or a thinker are in scope",
        "Ramban on Exodus 20",
        "Do not set yourself a word, page or item target",
        "No finding is a quote alone",
        'an item of kind "synthesis"',
        "No closing sentence that repeats",
        "Unseemly is not forbidden",
    ],
)
def test_the_research_is_told_to_go_deep(rule):
    assert rule in said()


def test_nothing_tells_it_to_stop_early():
    text = said() + PROMPT.read_text(encoding="utf-8")

    for old in ("You have at most", "{max_tool_calls}", "50 to 100", "Stop when", "five stages"):
        assert old not in text


def test_the_hebrew_style_is_that_of_a_study_book():
    assert "בשפה של ספר עיון נגיש" in said("he")


def test_no_prompt_holds_the_question_it_is_tested_on():
    for text in (PROMPT.read_text(encoding="utf-8"), PLAN_PROMPT.read_text(encoding="utf-8")):
        for words in ("radical thought", "מחשבה הרדיקלית", "מתודולוגי", "Guide for the Perplexed"):
            assert words not in text


# --- The plan ---

STEP = {"title": "What he says about the book", "points": ["Read the preface", "Whom is it for?"]}
STEPS = [STEP, {**STEP, "title": "Why conceal"}, {**STEP, "title": "Who disputes it"}]
CONTAINS = ["a comparison of views", "the central passages"]


class Shelf(Words):
    async def browse(self, path=""):
        return Listing(path or "Library", "", [], note="x" * 5000)


def plan(*steps, backend=None, **fields):
    run = make_run(limit_cost_usd=Decimal("2"), **fields)
    loop = ScriptedLoop({"plan": list(steps), "research": []}, "claude-sonnet-4-6")
    seen = []
    loop_run = loop.run

    async def watched(system, prompt, tools, limits, *rest):
        seen.append((system, tools, limits))
        return await loop_run(system, prompt, tools, limits, *rest)

    loop.run = watched
    result = async_to_sync(make_plan)(run, loop, Budget(run), lambda: False, backend)
    return result, [reply for _, reply in loop.replies], seen[0], run


def submit(**data):
    return {"tool": "submit_plan", "input": {"language": "en", "plan": STEPS, **data}}


def test_a_step_is_stored_as_its_title_and_its_points():
    result, *_ = plan(submit(report=CONTAINS))

    assert result.lines[0] == "What he says about the book\n- Read the preface\n- Whom is it for?"
    assert result.report == "a comparison of views\nthe central passages"


def test_bullets_and_breaks_the_model_adds_are_taken_out():
    step = {"title": "- One\ntitle", "points": ["• a  point", "- another"]}

    result, *_ = plan(submit(plan=[step, *STEPS[1:]]))

    assert result.lines[0] == "One title\n- a point\n- another"


@pytest.mark.parametrize("report", [None, "a list", [], [1, " "]])
def test_a_plan_without_a_usable_report_is_still_taken(report):
    result, *_ = plan(submit(**({} if report is None else {"report": report})))

    assert (len(result.lines), result.report) == (3, "")


@pytest.mark.parametrize(
    "steps, wrong",
    [
        (STEPS[:2], "has 2 steps"),
        (STEPS * 3, "has 9 steps"),
        ("one", "must be a list"),
        (["a", "b", "c"], "Step 1 is not a title with points"),
        ([{**STEP, "title": " "}, *STEPS[1:]], "Step 1 has no title"),
        ([{**STEP, "title": "x" * 91}, *STEPS[1:]], "title of step 1 is 91 characters"),
        ([{**STEP, "points": ["one"]}, *STEPS[1:]], "Step 1 has 1 point"),
        ([{**STEP, "points": ["a"] * 5}, *STEPS[1:]], "Step 1 has 5 points"),
        ([{**STEP, "points": ["a", "x" * 161]}, *STEPS[1:]], "A point of step 1 is 161"),
        ([{**STEP, "points": ["a", 2]}, *STEPS[1:]], "A point of step 1 is empty or not text"),
    ],
)
def test_a_wrong_plan_is_refused_by_name(steps, wrong):
    result, replies, *_ = plan(submit(plan=steps))

    assert result is None and wrong in replies[0].text


def test_the_longest_plan_fits_what_start_accepts():
    from research.serializers import MAX_PLAN_LINE_CHARS, MAX_PLAN_LINES

    step = {"title": "t" * 90, "points": ["p" * 160] * 4}

    result, *_ = plan(submit(plan=[step] * 7))

    assert len(result.lines) == 7 <= MAX_PLAN_LINES == 8
    assert len(result.lines[0]) <= MAX_PLAN_LINE_CHARS == 760


def test_the_planner_looks_into_the_library_without_touching_the_run(sefaria_tools):
    sefaria_tools.topics = [{"title": "Prophecy", "slug": "prophecy"}]
    sefaria_tools.topic_page = {"primaryTitle": {"en": "Prophecy"}}
    looks = [
        {"tool": "look_contents", "input": {"path": "Jewish Thought"}},
        {"tool": "look_topic", "input": {"query": "prophecy"}},
        {"tool": "look_find", "input": {"query": "prophecy"}},
        {"tool": "look_contents", "input": {}},
        {"tool": "look_find", "input": {"query": "a fifth"}},
    ]

    result, replies, (system, tools, limits), run = plan(*looks, submit(), backend=Shelf())

    assert result.lines
    assert [t.name for t in tools] == ["look_contents", "look_topic", "look_find", "submit_plan"]
    assert (limits.max_turns, limits.effort) == (6, "medium")
    assert "a few quick looks" in system and "{" not in system
    assert "Contents of Jewish Thought" in replies[0].text and len(replies[0].text) <= 3000
    assert "Topic: Prophecy" in replies[1].text
    assert replies[4].text == "No more looks. Call submit_plan now."
    assert ResearchRun.objects.get(pk=run.pk).tool_calls == 0
    assert not run.events.exists()


@pytest.mark.parametrize("setting", ["LOOKS_SECONDS", "LOOK_SECONDS"])
def test_a_look_never_holds_up_the_plan(monkeypatch, setting):
    class Slow(Words):
        async def find(self, query, *, book="", limit=10):
            await asyncio.sleep(5)
            return [Hit("Genesis 1:1", "late")]

    monkeypatch.setattr(planner, setting, 0 if setting == "LOOKS_SECONDS" else 0.01)
    look = {"tool": "look_find", "input": {"query": "q"}}

    result, replies, *_ = plan(look, submit(), backend=Slow())

    assert result.lines
    assert replies[0].text and "late" not in replies[0].text


# --- The run ---


def test_the_plan_and_what_the_report_will_hold_are_stored_and_shown(research_on):
    from research.tests.worker_fixtures import new_run, reload, worker

    run = new_run()
    w = worker(plan=[submit(report=CONTAINS, title="T")])

    w.run_once()

    run = reload(run)
    assert (run.status, len(run.plan)) == ("plan_ready", 3)
    assert run.plan_report == "a comparison of views\nthe central passages"


def post(path, **body):
    from rest_framework.test import APIClient

    url = f"/api/v2/research/{path}"
    return APIClient().post(url, {"userId": token(), **body}, format="json")


@pytest.mark.parametrize(
    "body, plan_, report, guarded",
    [
        ({}, ["a"], "old", []),
        ({"plan": ["a"], "plan_report": "old"}, ["a"], "old", []),
        ({"plan_report": "mine"}, ["a"], "mine", ["mine"]),
        ({"plan_report": ""}, ["a"], "", []),
        ({"plan": ["b\n- c"], "plan_report": "mine"}, ["b\n- c"], "mine", ["b\n- c\nmine"]),
        ({"plan": ["x" * 760] * 8}, ["x" * 760] * 8, "old", ["\n".join(["x" * 760] * 8)]),
    ],
)
def test_start_takes_an_edited_plan_and_report(
    research_on, monkeypatch, body, plan_, report, guarded
):
    checked = []
    monkeypatch.setattr(
        "research.planner.guard", lambda text, context="": checked.append(text) or 0
    )
    run = make_run(status="plan_ready", plan=["a"], plan_report="old")

    response = post(f"runs/{run.id}/start", **body)

    assert response.status_code == 200
    assert (response.json()["plan"], response.json()["planReport"]) == (plan_, report)
    assert checked == guarded


@pytest.mark.parametrize(
    "body", [{"plan_report": "x" * 601}, {"plan": ["x" * 761]}, {"plan": ["a"] * 9}]
)
def test_start_refuses_what_is_too_long(research_on, body):
    run = make_run(status="plan_ready", plan=["a"])

    assert post(f"runs/{run.id}/start", **body).status_code == 400


def test_a_deleted_conversation_takes_the_report_line_with_it():
    run = make_run(status="plan_ready", plan_report="what was asked")

    states.discard(run.pk)

    assert ResearchRun.objects.get(pk=run.pk).plan_report == ""


def test_the_database_keeps_a_default_for_code_without_the_column():
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_default FROM information_schema.columns"
            " WHERE table_name = 'research_researchrun' AND column_name = 'plan_report'"
        )
        assert cursor.fetchone()[0] == "''::text"
