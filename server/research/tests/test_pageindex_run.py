"""Deep research with the PageIndex service: availability, and whole runs through the worker,
the scripted loop and the recorded service."""

import logging

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.utils import timezone

from research import limits
from research.backends import pageindex
from research.backends.base import TooBroad
from research.ledger import Ledger
from research.loop.scripted import ScriptedLoop
from research.models import ResearchRun, ResearchWorker
from research.quotes import normalise
from research.report import check, parse, to_markdown
from research.tests.helpers import make_run
from research.tests.pageindex_fixtures import TOKEN, service
from research.tests.worker_fixtures import MODEL, PLAN, finding, library, new_run, queued, reload
from research.worker import Worker

pytestmark = pytest.mark.django_db
S = ResearchRun.Status

QUOTE = "מאימתי קורין את שמע בערבין"
# One letter off in one word: shown in the passage's own words
NEAR = "רבן גמליאל אומר עד שיעלה עמוד השחר. מעשה ובאו בניו מבית המשתה אמרו לו לא קריינו את שמע, אמר להם אם לא עלה עמוד השחר חייבין אתם לקרות"
REPORT = {
    "title": "The time for the evening Shema",
    "short_answer": [finding("The time is discussed.")["items"][0]],
    "findings": [
        {
            "heading": "The words",
            "items": [
                {
                    "kind": "quote",
                    "text": QUOTE,
                    "ref": "Berakhot 2a:1",
                    "translation": "From when, that is, from what time",
                },
                {"kind": "quote", "text": NEAR, "ref": "Berakhot 2a:3-4"},
            ],
        }
    ],
}
SCRIPT = [
    {"tool": "browse", "input": {"path": "Mishnah Berakhot"}},
    {"tool": "find", "input": {"query": "evening Shema"}},
    {"tool": "read", "input": {"ref": "Berakhot 2a"}},
    {"tool": "links", "input": {"ref": "Genesis 1:1"}},
    {"tool": "resolve", "input": {"ref": "Genesis 1:1"}},
    {"tool": "submit_report", "input": REPORT},
]


@pytest.fixture
def fake():
    with service() as fake:
        yield fake


@pytest.fixture(autouse=True)
def pageindex_chosen(research_on, fake, monkeypatch):
    research_on.DEEP_RESEARCH_BACKEND = "pageindex"
    research_on.PAGEINDEX_MCP_URL = fake.url
    research_on.PAGEINDEX_TOKEN = TOKEN
    research_on.DEEP_RESEARCH_POLL_SECONDS = 0.05
    research_on.DEEP_RESEARCH_MODEL = "claude-sonnet-4-6"
    monkeypatch.setattr(pageindex, "RETRY_DELAYS", (0.05,))
    monkeypatch.setattr("research.worker.BACKEND_CHECK_SECONDS", 0)
    return research_on


def scripted(script=SCRIPT) -> Worker:
    return Worker(ScriptedLoop({"plan": [], "research": list(script)}, MODEL))


@pytest.mark.parametrize("language", ["en", "he"])
def test_a_whole_run(fake, language, category_lookups):
    run = queued(language=language)

    assert scripted().run_once()
    done = reload(run)

    assert (done.status, done.stop_reason, done.sources_read) == (S.DONE, "", 1)
    assert [e.type for e in done.events.all()] == [
        "browse",
        "search",
        "read",
        "links",
        "check",
        "write",
    ]
    exact, near = done.report["findings"][0]["items"]
    assert exact["text"] == QUOTE
    assert near["text"] != NEAR and "לא קרינו את שמע" in normalise(
        near["text"]
    )  # the source's words
    source = done.report["sources"][0]
    assert (source["ref"], source["he"], source["version"]) == ("Berakhot 2a", "ברכות ב׳ א", "")
    assert source["url"] == "https://www.sefaria.org/Berakhot.2a"
    # The saved report says so itself: the setting can change after it
    assert done.report["stats"]["pageindex"] is True
    if language == "en":
        assert exact["translation"] and exact["translated_by"] == ""
    assert TOKEN not in str(done.report) + str([e.args for e in done.events.all()])
    stored = str(list(run.sources.values()))
    assert TOKEN not in stored and fake.url not in stored
    # The service names no category: it is asked of the run's Sefaria, once for the book.
    assert done.events.get(type="read").args["category"] == source["category"] == "Talmud"
    assert run.sources.first().category == "Talmud"
    assert len(category_lookups.requests) == 1


def test_a_category_that_cannot_be_looked_up_does_not_fail_the_read(category_lookups):
    async def fail():
        raise RuntimeError("down")

    category_lookups.answer = fail
    run = queued()

    scripted().run_once()

    done = reload(run)
    assert (done.status, done.tool_calls, done.sources_read) == (S.DONE, 5, 1)
    assert done.events.get(type="read").args["category"] == ""
    assert done.report["sources"][0]["category"] == ""


def test_without_the_service_research_is_unavailable_and_the_run_waits(fake, caplog, monkeypatch):
    fake.stop()
    run = queued()
    worker = scripted()

    monkeypatch.setattr(logging.getLogger("chat"), "propagate", True)  # for caplog
    with caplog.at_level(logging.WARNING, "chat.research"):
        assert not worker.run_once()
        assert not worker.run_once()

    assert not limits.worker_available()
    assert reload(run).status == S.QUEUED
    said = [r.getMessage() for r in caplog.records if "unavailable" in r.getMessage()]
    assert len(said) == 1
    assert TOKEN not in said[0] and fake.url not in said[0] and run.question not in said[0]

    fake.start()
    assert worker.run_once()
    assert limits.worker_available() and reload(run).status == S.DONE


def test_without_an_address_research_is_unavailable(pageindex_chosen):
    pageindex_chosen.PAGEINDEX_MCP_URL = ""
    ResearchWorker.objects.all().delete()

    assert not scripted().run_once()
    assert not limits.worker_available()


def test_a_stop_is_finished_while_the_service_is_down(fake):
    fake.stop()
    run = new_run(S.STOPPING, plan=PLAN, started_at=timezone.now())

    assert scripted().run_once()
    assert reload(run).status == S.STOPPED


def test_a_library_that_fails_in_mid_run_says_it_could_not_answer(fake):
    run = queued()
    fake.mode = "tool_error"  # the health check passes, the calls do not

    assert scripted().run_once()

    assert "failed" in [e.type for e in reload(run).events.all()]
    assert not reload(run).sources.exists()


def test_the_worker_refuses_an_unknown_backend_at_startup(pageindex_chosen):
    pageindex_chosen.DEEP_RESEARCH_BACKEND = "elastic"
    pageindex_chosen.DEEP_RESEARCH_MODE = "all"

    http_log = logging.getLogger("httpx")  # the command quietens it
    before = http_log.level

    try:
        with pytest.raises(ImproperlyConfigured, match="DEEP_RESEARCH_BACKEND"):
            call_command("run_research_worker")
    finally:
        http_log.setLevel(before)


def test_a_worker_with_its_own_library_is_not_checked(fake):
    fake.stop()
    queued()

    assert Worker(ScriptedLoop({"research": []}, MODEL), library).run_once()


def test_a_whole_work_is_answered_with_what_to_do():
    from asgiref.sync import async_to_sync

    from research.agent import ResearchAgent
    from research.budget import Budget

    class Whole:
        async def read(self, ref):
            raise TooBroad(ref)

    run = queued()
    tools = ResearchAgent(run, Whole(), None, Budget(run)).tools()
    read = next(t for t in tools if t.name == "read")
    reply = async_to_sync(read.run)({"ref": "Genesis"})

    assert reply.is_error and "whole work" in reply.text


def test_an_unnamed_version_is_not_named_in_the_report():
    from research.backends.base import Passage, Segment, Version

    ledger = Ledger(make_run())
    hebrew = Version("", "he", "rtl", [Segment("Berakhot 2a:2", "וחכמים אומרים עד חצות")])
    english = Version("", "en", "ltr", [Segment("Berakhot 2a:2", "The Sages say: Until midnight.")])
    ledger.save(Passage("Berakhot 2a:2", "ברכות ב׳ א:ב׳", [hebrew, english], 1))
    item = {
        "kind": "quote",
        "text": "וחכמים אומרים עד חצות",
        "ref": "Berakhot 2a:2",
        "translation": "The Sages say: Until midnight.",
    }
    report = check(parse({"title": "T", "short_answer": [item], "findings": []}), ledger).report

    assert report.short_answer[0].translated_by == ""
    markdown = to_markdown(report)
    assert "*Translation from the library:* The Sages say" in markdown
    assert markdown.endswith("(https://www.sefaria.org/Berakhot.2a.2)")


def test_hebrew_report_drops_a_copy_of_the_quote_but_keeps_an_unnamed_translation():
    from research.backends.base import Passage, Segment, Version

    ledger = Ledger(make_run(language="he"))
    aramaic = "אמר רבא הלכתא כוותיה"
    hebrew = "אמר רבא ההלכה כמותו"
    versions = [
        Version("", "he", "rtl", [Segment("Berakhot 2a:2", aramaic)]),
        Version("", "en", "ltr", [Segment("Berakhot 2a:2", "Rava said so.")]),
    ]
    ledger.save(Passage("Berakhot 2a:2", "x", versions, 1))
    base = {"kind": "quote", "text": aramaic, "ref": "Berakhot 2a:2"}
    copy = {**base, "translation": aramaic}
    own = {**base, "translation": hebrew.replace("אמר רבא", "רבא אמר שכן")}
    published = {**base, "translation": "Rava said so."}
    report = parse({"title": "T", "short_answer": [copy, own, published], "findings": []})
    items = check(report, ledger).report.short_answer

    assert items[0].translation == ""
    assert items[1].translated_by == "assistant"
    assert (items[2].translation, items[2].translated_by) == ("Rava said so.", "")


def test_a_restart_in_mid_run_does_not_show(fake):
    async def restart():
        fake.stop()
        fake.start()

    run = queued()
    script = [
        {"tool": "read", "input": {"ref": "Genesis 1:1"}},
        {"call": restart},
        {"tool": "read", "input": {"ref": "Berakhot 2a"}},
    ]

    assert scripted(script).run_once()

    assert reload(run).sources_read == 2
    assert "failed" not in [e.type for e in reload(run).events.all()]


MEANING = {"results": [{"ref": "Berakhot 4b:1", "text": "The Sages made a fence."}]}


def found_by(worker) -> str:
    return next(reply.text for name, reply in worker.loop.replies if name == "find")


def test_a_run_searches_by_the_words_and_by_the_meaning(sefaria_tools):
    sefaria_tools.meaning = MEANING
    run = queued()
    worker = scripted()

    worker.run_once()

    assert reload(run).status == S.DONE
    text = found_by(worker)
    assert "[words]" in text and "Berakhot 4b:1 [meaning]: The Sages made a fence." in text
    assert [e.type for e in reload(run).events.all()].count("search") == 1


def test_a_word_search_that_hangs_leaves_the_meaning_and_the_reading(
    fake, sefaria_tools, monkeypatch
):
    monkeypatch.setattr("research.search.SEARCH_SECONDS", 0.3)
    sefaria_tools.meaning = MEANING

    async def hang():
        fake.mode = "hang"

    async def recover():
        fake.mode = ""

    run = queued()
    script = [
        {"call": hang},
        {"tool": "find", "input": {"query": "evening Shema"}},
        {"call": recover},
        {"tool": "read", "input": {"ref": "Berakhot 2a"}},
    ]
    worker = scripted(script)

    worker.run_once()

    assert "[meaning]" in found_by(worker) and "did not answer" in found_by(worker)
    assert reload(run).sources_read == 1
