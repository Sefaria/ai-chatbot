"""Whole runs through the worker and the scripted loop, on Postgres."""

import logging
import threading
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.db import OperationalError, connection, transaction
from django.utils import timezone

from chat.models import ChatMessage, ChatSession, ConversationSummary
from research import states
from research.backends.base import Listing
from research.models import ResearchRun, ResearchSource, ResearchWorker
from research.tests.worker_fixtures import (
    ASK,
    BIG,
    FIND,
    NOTE,
    PLAN,
    PLANNED,
    QUOTE,
    READ,
    finding,
    library,
    new_run,
    press_stop,
    queued,
    reload,
    submit,
    worker,
)

pytestmark = pytest.mark.django_db
S = ResearchRun.Status


@pytest.fixture(autouse=True)
def fast(research_on):
    research_on.DEEP_RESEARCH_POLL_SECONDS = 0.05
    research_on.DEEP_RESEARCH_REPORT_RESERVE_SECONDS = 90
    research_on.DEEP_RESEARCH_REPORT_RESERVE_USD = Decimal("0.4")
    research_on.DEEP_RESEARCH_PLAN_SECONDS = 60
    research_on.DEEP_RESEARCH_PLAN_TTL_HOURS = 24
    research_on.DEEP_RESEARCH_LEASE_SECONDS = 30
    research_on.DEEP_RESEARCH_MODEL = "claude-sonnet-4-6"
    return research_on


def events(run):
    return [e.type for e in run.events.all()]


def answer_message(run):
    return ChatMessage.objects.get(message_id=reload(run).report_message_id)


def test_happy_path_from_question_to_saved_report():
    run = new_run()
    w = worker()

    assert w.run_once()
    planned = reload(run)
    assert (planned.status, planned.plan, planned.lease_owner) == (S.PLAN_READY, PLAN, "")
    assert planned.cost_usd > 0
    assert planned.title == ""  # the planner sent none

    states.move(run.id, S.QUEUED)
    assert w.run_once()
    done = reload(run)

    assert (done.status, done.stop_reason, done.tool_calls, done.sources_read) == (S.DONE, "", 2, 1)
    assert done.cost_usd > planned.cost_usd
    assert done.report["partial"] is False
    assert done.report["findings"][1]["items"][0]["kind"] == "quote"
    assert events(run) == ["search", "read", "check", "write"]
    assert done.events.get(type="read").args["category"] == "Talmud"
    assert {s.category for s in done.sources.all()} == {"Talmud"}
    assert {s["category"] for s in done.report["sources"]} == {"Talmud"}
    assert "pageindex" not in done.report["stats"]  # its library is the Sefaria API
    message = answer_message(run)
    assert (message.role, message.message_kind, message.status) == (
        "assistant",
        "research_report",
        "success",
    )
    assert "The evening Shema" in message.content
    question = ChatMessage.objects.get(message_id=run.message_id)
    assert question.response_message == message
    session = ChatSession.objects.get(session_id=run.session_id)
    assert (session.turn_count, session.total_cost_usd) == (1, done.cost_usd)
    summary = ConversationSummary.objects.get(session=session)
    assert "The Mishnah discusses the time." in summary.text
    assert (
        summary.texts_referenced
        == ["Berakhot 2a", "Berakhot 2a:1"][: len(summary.texts_referenced)]
    )
    assert "Berakhot 2a" in session.conversation_summary
    assert not w.run_once()
    assert ResearchWorker.objects.filter(worker_id=w.id).exists()


def test_clarifying_question_then_a_plan_and_never_a_second_question():
    run = new_run()
    w = worker(plan=[ASK, PLANNED])

    w.run_once()
    asked = reload(run)
    assert (asked.status, asked.clarification) == (S.NEEDS_ANSWER, "Include later codes?")
    assert not w.run_once()

    states.move(run.id, S.PLANNING, answer="Yes")
    w.run_once()

    assert (reload(run).status, reload(run).plan) == (S.PLAN_READY, PLAN)
    assert "Their answer: Yes" in w.loop.prompts[-1][1]


def test_the_planners_title_is_stored_with_the_plan():
    run = new_run()
    titled = {"tool": "submit_plan", "input": {**PLANNED["input"], "title": "Evening Shema"}}

    worker(plan=[titled]).run_once()

    assert (reload(run).status, reload(run).title) == (S.PLAN_READY, "Evening Shema")


def test_a_skipped_question_still_ends_in_a_plan():
    run = new_run(clarification="Which period?", answer="")
    w = worker(plan=[ASK, PLANNED])

    w.run_once()

    assert reload(run).status == S.PLAN_READY
    assert "skipped" in w.loop.prompts[0][1]


def test_a_planner_that_hands_in_nothing_fails_the_run_and_says_so():
    run = new_run()

    worker(plan=[{"text": "no"}]).run_once()

    assert (reload(run).status, reload(run).stop_reason) == (S.FAILED, "error")
    message = ChatMessage.objects.get(role="assistant")
    assert (message.status, message.message_kind) == ("failed", "research_report")


def test_the_edited_plan_is_what_the_research_is_given():
    queued(plan=["My own line"], clarification="Which?", answer="The early ones")
    w = worker()

    w.run_once()

    assert "1. My own line" in w.loop.prompts[0][1]
    assert "The early ones" in w.loop.prompts[0][1]
    assert "Write the report in English" in w.loop.prompts[0][0]


def test_the_tool_limit_refuses_the_next_call_and_marks_the_report_partial():
    run = queued(limit_tool_calls=2)
    w = worker(research=[FIND, READ, FIND, submit()])

    w.run_once()

    assert (reload(run).status, reload(run).stop_reason) == (S.PARTIAL, "tool_limit")
    assert reload(run).tool_calls == 2
    assert reload(run).report["partial_reason"] == "limit"
    assert "limit is reached" in w.loop.replies[2][1].text


def test_near_the_time_limit_no_research_starts_but_the_report_is_written():
    run = queued(started_at=timezone.now() - timedelta(seconds=400))

    worker(research=[READ, submit()]).run_once()

    done = reload(run)
    assert (done.status, done.stop_reason, done.tool_calls) == (S.PARTIAL, "time_limit", 0)


def test_the_time_limit_cuts_a_call_that_is_still_running():
    run = queued(limit_seconds=1)

    worker(research=[READ, NOTE, {"sleep": 20}, submit()]).run_once()

    done = reload(run)
    assert (done.status, done.stop_reason) == (S.PARTIAL, "time_limit")
    assert done.report["findings"][0]["items"][0]["text"] == "A noted finding."
    assert done.finished_at - done.started_at < timedelta(seconds=10)


def test_the_cost_reserve_and_the_cost_limit():
    reserve = queued(limit_cost_usd=Decimal("1.7"))
    worker(research=[{**FIND, "usage": BIG}, submit()]).run_once()
    assert (reload(reserve).stop_reason, reload(reserve).tool_calls) == ("cost_limit", 0)

    over = queued(limit_cost_usd=Decimal("1"))
    worker(research=[READ, NOTE, {**FIND, "usage": BIG}, submit()]).run_once()

    done = reload(over)
    assert (done.status, done.stop_reason, done.tool_calls) == (S.PARTIAL, "cost_limit", 1)
    assert done.cost_usd > Decimal("1")
    assert done.report["partial_reason"] == "limit"


def test_an_unknown_model_is_an_error_and_not_free():
    run = queued()

    worker(research=[{**FIND, "model": "a-model-with-no-price"}]).run_once()

    assert (reload(run).status, reload(run).stop_reason) == (S.FAILED, "error")
    assert reload(run).report is None


def test_stop_while_queued_is_never_researched():
    run = queued()
    states.stop(run.id)

    assert not worker().run_once()
    assert reload(run).status == S.CANCELLED


def test_stop_while_planning_discards_the_plan():
    run = new_run()

    worker(plan=[press_stop(run), {"sleep": 20}, PLANNED]).run_once()

    assert (reload(run).status, reload(run).plan) == (S.CANCELLED, [])


def test_stop_while_reading_gives_what_was_noted():
    run = queued()

    worker(research=[READ, NOTE, press_stop(run), {"sleep": 20}, submit()]).run_once()

    done = reload(run)
    assert (done.status, done.stop_reason) == (S.STOPPED, "user")
    assert done.report["partial_reason"] == "stopped"
    assert done.report["title"] == run.question
    assert "A noted finding." in answer_message(run).content
    assert done.finished_at - done.started_at < timedelta(seconds=5)


def test_a_report_that_arrives_after_stop_is_discarded():
    run = queued()

    worker(research=[READ, press_stop(run), submit()]).run_once()

    done = reload(run)
    assert done.status == S.STOPPED
    assert done.report["partial_reason"] == "stopped"
    assert done.report["findings"] == []
    assert [s["ref"] for s in done.report["sources"]] == ["Berakhot 2a"]
    assert "The evening Shema" not in answer_message(run).content


class Crash(BaseException):
    """The process dies: nothing is cleaned up."""


async def crash():
    raise Crash


def die_and_lose_the_lease(run, research):
    with pytest.raises(Crash):
        worker(research=research).run_once()
    left = reload(run)
    assert (left.status, bool(left.lease_owner)) == (S.RUNNING, True)
    assert not worker().run_once()  # the lease still holds
    ResearchRun.objects.filter(pk=run.pk).update(lease_expires_at=timezone.now())


def test_one_resume_after_a_crash_from_the_ledger_and_notes():
    run = queued()
    die_and_lose_the_lease(run, [READ, NOTE, {"call": crash}])
    before = reload(run)
    w = worker(research=[submit()])

    w.run_once()

    done = reload(run)
    assert (done.status, done.attempt, done.started_at) == (S.DONE, 2, before.started_at)
    assert done.cost_usd > before.cost_usd
    assert done.tool_calls == 1
    prompt = w.loop.prompts[0][1]
    assert "Berakhot 2a" in prompt and "A noted finding." in prompt


def test_a_second_crash_ends_with_what_was_checked_and_no_model_call():
    run = queued()
    die_and_lose_the_lease(run, [READ, NOTE, {"call": crash}])
    die_and_lose_the_lease(run, [{"call": crash}])
    w = worker()

    w.run_once()

    done = reload(run)
    assert (done.status, done.stop_reason) == (S.PARTIAL, "error")
    assert done.report["partial_reason"] == "failed"
    assert done.report["findings"]
    assert w.loop.prompts == []


def test_a_stop_on_a_crashed_run_ends_it_as_stopped():
    run = queued()
    die_and_lose_the_lease(run, [READ, {"call": crash}])
    states.stop(run.id)
    w = worker()

    w.run_once()

    assert reload(run).status == S.STOPPED
    assert w.loop.prompts == []


@pytest.mark.parametrize("status", [S.PLANNING, S.QUEUED])
def test_shutdown_gives_the_run_back_without_counting_a_crash(status):
    run = new_run(status, plan=PLAN)
    w = worker()

    async def terminate():
        w.shutdown()

    w.loop.script = {k: [{"call": terminate}, {"sleep": 20}] for k in ("plan", "research")}
    w.run_once()

    left = reload(run)
    assert (left.lease_owner, left.attempt, left.report) == ("", 0, None)
    assert worker().run_once()
    assert reload(run).status in (S.PLAN_READY, S.DONE)


def test_a_bad_quote_gets_one_repair():
    run = queued()
    w = worker(research=[READ, submit("words that are not there at all"), submit()])

    w.run_once()

    assert "not word for word" in w.loop.replies[1][1].text
    assert reload(run).status == S.DONE
    assert reload(run).report["findings"][1]["items"][0]["kind"] == "quote"


@pytest.mark.parametrize("resubmits", [True, False])
def test_a_quote_still_wrong_is_removed(resubmits):
    run = queued()
    elsewhere = finding("Creation is described.", "Genesis 1:1")
    words = finding()
    words["heading"] = "The words"
    words["items"] = [{"kind": "quote", "text": "words that are not there", "ref": "Berakhot 2a:1"}]
    bad = submit(short_answer=[], findings=[elsewhere, words])
    genesis = {"tool": "read", "input": {"ref": "Genesis 1:1"}}
    steps = [READ, genesis, bad, bad] if resubmits else [READ, genesis, bad]

    worker(research=steps).run_once()

    done = reload(run)
    assert done.status == S.DONE
    assert [f["heading"] for f in done.report["findings"]] == ["The time"]
    assert "not there" not in answer_message(run).content


def test_a_malformed_report_and_note_are_refused():
    run = queued()
    broken = {"tool": "submit_report", "input": {"title": "x"}}
    w = worker(research=[READ, {"tool": "note", "input": {}}, broken, broken, submit()])

    w.run_once()

    assert [r.is_error for _, r in w.loop.replies] == [False, True, True, True, False]
    assert reload(run).status == S.DONE


def test_nothing_found_is_said_as_such():
    run = queued()
    empty = submit(short_answer=[], findings=[], not_found=["A source on this."])

    worker(research=[{"tool": "find", "input": {"query": "nothing"}}, empty]).run_once()

    done = reload(run)
    assert done.status == S.DONE
    assert done.report["not_found"] == ["Not found in these searches: A source on this."]
    assert done.report["sources"] == []


def test_a_report_left_empty_by_the_check_becomes_a_partial_list_of_sources():
    run = queued()
    empty = submit(short_answer=[], findings=[])

    worker(research=[READ, empty]).run_once()

    assert (reload(run).status, reload(run).stop_reason) == (S.PARTIAL, "error")
    assert [s["ref"] for s in reload(run).report["sources"]] == ["Berakhot 2a"]


def unreachable_links(base_url):
    search = library()

    async def links(ref):
        raise ConnectionError("no answer")

    search.links = links
    return search


def test_a_library_failure_is_shown_and_the_research_goes_on():
    run = queued()
    w = worker(research=[{"tool": "read", "input": {"ref": "Nowhere 1"}}, FIND, READ, submit()])

    w.run_once()

    assert w.loop.replies[0][1].is_error
    assert reload(run).status == S.DONE

    other = queued()
    w = worker(research=[{"tool": "links", "input": {"ref": "Berakhot 2a"}}, READ, submit()])
    w.backend_factory = unreachable_links
    w.run_once()
    assert events(other)[0] == "failed"
    assert reload(other).status == S.DONE


def test_a_ref_the_library_does_not_know_asks_for_its_spelling():
    queued()
    w = worker(research=[{"tool": "read", "input": {"ref": "Nowhere 1"}}, READ, submit()])

    w.run_once()

    assert "spelling" in w.loop.replies[0][1].text


def test_two_workers_and_one_run():
    run = queued()
    first, second = worker(), worker()

    assert first.claim().pk == run.pk
    assert second.claim() is None
    assert reload(run).lease_owner == first.id


@pytest.mark.django_db(transaction=True)
def test_a_run_being_claimed_is_skipped_by_another_connection():
    queued()
    seen = []

    def other():
        seen.append(worker().claim())
        connection.close()

    with transaction.atomic():
        assert worker().claim()
        thread = threading.Thread(target=other)
        thread.start()
        thread.join(timeout=5)
    assert seen == [None]


def test_a_lost_lease_writes_nothing():
    from asgiref.sync import sync_to_async

    run = queued()

    async def take_over():
        await sync_to_async(ResearchRun.objects.filter(pk=run.pk).update)(lease_owner="other")

    worker(research=[READ, {"call": take_over}, {"sleep": 20}, submit()]).run_once()

    assert (reload(run).status, reload(run).report) == (S.RUNNING, None)
    assert ResearchSource.objects.filter(run=run).exists()
    assert not ChatMessage.objects.filter(role="assistant").exists()


@pytest.mark.parametrize("status", [S.NEEDS_ANSWER, S.PLAN_READY])
def test_a_run_nobody_came_back_to_expires(status):
    old, fresh = new_run(status), new_run(status)
    ResearchRun.objects.filter(pk=old.pk).update(updated_at=timezone.now() - timedelta(hours=25))

    worker().run_once()

    assert (reload(old).status, reload(fresh).status) == (S.EXPIRED, status)


def test_a_database_that_goes_away_does_not_kill_the_worker():
    w = worker()
    calls = []

    def run_once():
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("gone")
        w.shutdown()
        return False

    with patch.object(w, "run_once", run_once), patch("research.worker.close_old_connections"):
        w.run_forever()

    assert len(calls) == 2


def test_logs_hold_no_research_text(caplog):
    secret = ["Zebrafish", "Quokka", "Narwhal", "Axolotl", "Pangolin", "Okapi"]
    question, asked, line, query, claim, note = (f"{word} text" for word in secret)
    run = new_run(question=question)
    steps = [{"title": t, "points": [line, "b"]} for t in (line, "b", "c")]
    plan = {"tool": "submit_plan", "input": {"language": "en", "plan": steps}}
    ask = {"tool": "submit_plan", "input": {"language": "en", "question": asked}}
    research = [
        {"tool": "find", "input": {"query": query}},
        READ,
        {"tool": "read", "input": {"ref": query}},
        {"tool": "links", "input": {"ref": query}},
        {"tool": "note", "input": finding(note)},
        submit(findings=[finding(claim)], title=claim),
    ]
    loggers = [logging.getLogger(name) for name in ("", "chat", "django")]
    levels = [logger.level for logger in loggers]
    caplog.handler.setLevel(logging.DEBUG)
    for logger in loggers:
        logger.addHandler(caplog.handler)
        logger.setLevel(logging.DEBUG)
    try:
        w = worker(plan=[ask, plan], research=research)
        w.run_once()
        states.move(run.id, S.PLANNING, answer=asked)
        w.run_once()
        states.move(run.id, S.QUEUED)
        w.run_once()
    finally:
        for logger, level in zip(loggers, levels, strict=True):
            logger.removeHandler(caplog.handler)
            logger.setLevel(level)

    assert reload(run).status == S.DONE
    assert f"run={run.id}" in caplog.text and "cost=" in caplog.text
    # Django's own SQL debug log is off outside DEBUG; every other line is checked.
    lines = [r.getMessage() for r in caplog.records if r.name != "django.db.backends"]
    text = "\n".join(lines)
    assert not [word for word in secret if word in text]
    assert "Berakhot" not in text


def test_planning_and_research_share_one_budget():
    run = new_run()
    w = worker(plan=[{**PLANNED, "usage": {"output_tokens": 110_000}}])
    w.run_once()
    states.move(run.id, S.QUEUED)
    w.run_once()

    assert reload(run).stop_reason == "cost_limit"
    assert reload(run).cost_usd > Decimal("1.5")


def test_a_report_handed_in_stays_complete_when_the_money_then_runs_out():
    run = queued(limit_cost_usd=Decimal("1"))

    worker(research=[READ, submit(), {"text": "Done.", "usage": BIG}]).run_once()

    assert (reload(run).status, reload(run).stop_reason) == (S.DONE, "")


def test_steps_are_named_as_the_widget_names_them():
    run = queued(search_sources=["pageindex"])  # no other search to answer in its place

    def unreachable_search(base_url):
        search = library(base_url)

        async def find(query, *, book="", limit=10):
            raise TimeoutError

        search.find = find
        return search

    async def browse(path=""):
        return Listing("", "")

    def top_of_library(base_url):
        search = unreachable_search(base_url)
        search.browse = browse
        return search

    w = worker(research=[FIND, {"tool": "browse", "input": {}}, READ, submit()])
    w.backend_factory = top_of_library
    w.run_once()

    steps = [(e.type, e.args) for e in run.events.all()]
    assert steps[1] == ("failed", {"type": "search"})  # after the search it was
    assert "browse" not in [type_ for type_, _ in steps]  # nothing to name


# --- The repair is small: only corrections are sent ---

WRONG = "words that are not there at all"
READ_GENESIS = {"tool": "read", "input": {"ref": "Genesis 1:1"}}


def with_one_bad_quote():
    """A claim on another passage, which stands, and a quote that fails."""
    stands = finding("Creation is described.", "Genesis 1:1")
    words = {
        "heading": "The words",
        "items": [{"kind": "quote", "text": WRONG, "ref": "Berakhot 2a:1"}],
    }
    return submit(short_answer=[], findings=[stands, words])


def correction(**fields):
    one = {"id": "findings[1].items[0]", **fields}
    return {"tool": "correct_report", "input": {"corrections": [one]}}


def kinds(run):
    return [[i["kind"] for i in f["items"]] for f in reload(run).report["findings"]]


def test_a_correction_repairs_a_quote_and_keeps_the_rest():
    run = queued()
    w = worker(research=[READ, READ_GENESIS, with_one_bad_quote(), correction(text=QUOTE)])

    w.run_once()

    asked, answered = w.loop.replies[2][1], w.loop.replies[3][1]
    assert "correct_report" in asked.text and "findings[1].items[0]: " in asked.text
    assert (answered.is_error, answered.text) == (False, "Accepted. Write nothing more.")
    assert reload(run).status == S.DONE
    assert kinds(run) == [["claim"], ["quote"]]
    assert reload(run).report["title"] == "The evening Shema"
    assert events(run) == ["read", "read", "check", "check", "write"]


@pytest.mark.parametrize(
    "data", [None, {}, {"corrections": "all"}, {"corrections": []}, {"corrections": [{"id": 1}]}]
)
def test_a_correction_that_still_fails_ends_the_repair(data):
    run = queued()
    first = correction(text="still not there") if data is None else None
    step = first or {"tool": "correct_report", "input": data}
    w = worker(research=[READ, READ_GENESIS, with_one_bad_quote(), step, correction(text=QUOTE)])

    w.run_once()

    assert w.loop.replies[3][1].text == "Accepted. Write nothing more."
    assert len(w.loop.replies) == 4  # an accepted report ends the research
    assert reload(run).status == S.DONE
    assert kinds(run) == [["claim"]]


def test_a_correction_goes_through_the_same_checks():
    run = queued()
    w = worker(
        research=[
            READ,
            READ_GENESIS,
            with_one_bad_quote(),
            correction(text=QUOTE, ref="Exodus 1:1"),
        ]
    )

    w.run_once()

    assert kinds(run) == [["claim"]]  # Exodus was never opened


def test_there_is_nothing_to_correct_before_a_report():
    run = queued()
    w = worker(research=[READ, correction(text=QUOTE), submit()])

    w.run_once()

    assert w.loop.replies[1][1].is_error
    assert "submit_report" in w.loop.replies[1][1].text
    assert reload(run).status == S.DONE


def test_a_stop_during_the_repair_keeps_the_cleaned_report():
    run = queued()

    worker(
        research=[READ, READ_GENESIS, with_one_bad_quote(), press_stop(run), {"sleep": 20}]
    ).run_once()

    done = reload(run)
    assert (done.status, done.stop_reason) == (S.STOPPED, "user")
    assert (done.report["partial"], done.report["partial_reason"]) == (True, "stopped")
    assert done.report["title"] == "The evening Shema"
    assert kinds(run) == [["claim"]]


@pytest.mark.parametrize(
    "limits,during",
    [
        ({"limit_seconds": 1}, {"sleep": 20}),
        ({"limit_cost_usd": Decimal("1")}, {"text": "Fixing.", "usage": BIG}),
    ],
)
def test_running_out_during_the_repair_keeps_the_cleaned_report(limits, during):
    run = queued(**limits)
    w = worker(research=[READ, READ_GENESIS, with_one_bad_quote(), during, correction(text=QUOTE)])

    w.run_once()

    done = reload(run)
    assert done.status == S.DONE
    assert kinds(run) == [["claim"]]
    assert done.finished_at - done.started_at < timedelta(seconds=10)


@pytest.mark.parametrize("data", [None, [], "text"])
def test_a_correction_that_is_not_an_object_ends_the_repair(data):
    run = queued()

    worker(
        research=[
            READ,
            READ_GENESIS,
            with_one_bad_quote(),
            {"tool": "correct_report", "input": data},
        ]
    ).run_once()

    done = reload(run)
    assert (done.status, done.stop_reason) == (S.DONE, "")
    assert kinds(run) == [["claim"]]


def test_an_accepted_report_ends_the_research_at_once():
    run = queued()

    worker(research=[READ, submit(), {"sleep": 20}]).run_once()

    done = reload(run)
    assert (done.status, done.stop_reason) == (S.DONE, "")
    assert done.finished_at - done.started_at < timedelta(seconds=5)


def test_an_accepted_plan_ends_the_planning_at_once():
    run = new_run()
    started = timezone.now()

    worker(plan=[PLANNED, {"sleep": 20}]).run_once()

    assert (reload(run).status, reload(run).plan) == (S.PLAN_READY, PLAN)
    assert timezone.now() - started < timedelta(seconds=5)
