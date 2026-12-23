"""The record of each run for analysis: off unless a project is named, sent after the run has
ended, and never in its way. Braintrust is a fake: nothing leaves."""

import io
import json
import logging

import httpx
import pytest
from django.core.management import call_command
from django.db import connection
from rest_framework.test import APIClient

from chat.models import ChatMessage
from research import record, states
from research.history import discard_session, report_context
from research.models import ResearchRun
from research.tests.helpers import make_run, token
from research.tests.worker_fixtures import PLAN, RESEARCH, new_run, queued, reload, submit, worker

pytestmark = pytest.mark.django_db
KEY = "a-braintrust-test-key"


class Braintrust:
    def __init__(self):
        self.requests, self.events, self.status = [], [], 200

    def __call__(self, request):
        self.requests.append(request)
        body = json.loads(request.content)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "no"})
        if request.url.path == "/v1/project":
            return httpx.Response(200, json={"id": "p1", "name": body["name"]})
        self.events += body["events"]
        return httpx.Response(200, json={"row_ids": [e["id"] for e in body["events"]]})


@pytest.fixture
def braintrust(monkeypatch):
    fake = Braintrust()
    monkeypatch.setattr(record, "TRANSPORT", httpx.MockTransport(fake))
    monkeypatch.setenv("BRAINTRUST_API_KEY", KEY)
    return fake


@pytest.fixture
def recording(research_on, braintrust):
    research_on.BRAINTRUST_LOGGING_ENABLED = True
    research_on.DEEP_RESEARCH_BRAINTRUST_PROJECT = "Deep Research"
    research_on.APP_COMMIT = "abc123"
    return research_on


def post(path, **body):
    return APIClient().post(f"/api/v2/research/{path}", {"userId": token(), **body}, format="json")


def create():
    return post("runs", sessionId="s1", messageId="m1", text="A question?").json()["id"]


def finished(research=RESEARCH, plan=PLAN):
    """A run created through the API, planned, started with `plan` and researched."""
    run_id = create()
    one = worker(research=research)
    one.run_once()
    assert post(f"runs/{run_id}/start", plan=plan).status_code == 200
    one.run_once()
    return ResearchRun.objects.get(pk=run_id)


def test_off_by_default_nothing_is_marked_or_sent(research_on, braintrust):
    run = finished()
    record.sweep()

    assert run.status == "done" and run.trace == "" and not braintrust.requests


def test_logging_switched_off_as_a_whole_keeps_this_off_too(recording):
    recording.BRAINTRUST_LOGGING_ENABLED = False

    assert finished().trace == ""


def test_a_finished_run_becomes_one_trace(recording, braintrust):
    edited = ["Only this", "and this"]
    run = finished(plan=edited)
    assert not braintrust.requests  # nothing is sent while a run is worked on

    record.sweep()
    record.sweep()

    (event,) = braintrust.events
    assert event["id"] == event["span_id"] == event["root_span_id"] == str(run.id)
    assert event["input"] == "A question?"
    assert event["output"]["title"] == "The evening Shema"
    data = event["metadata"]
    assert data["plan_proposed"] == PLAN and data["plan"] == edited
    assert data["user"] == run.user_id  # the stored id chat uses, never Sefaria's own
    assert data["status"] == "done" and data["app_version"] == "abc123"
    assert data["sources"] == ["pageindex", "semantic", "topics", "dictionaries"]
    assert [s["type"] for s in data["steps"]][:2] == ["search", "read"]
    assert data["steps"][0]["args"]["query"] == "evening Shema"
    assert data["passages"] == ["Berakhot 2a"]
    assert data["checks"] and data["checks"][-1]["replaced"] == 0
    assert data["follow_up"] is False and data["sheet"] is False
    metrics = event["metrics"]
    assert metrics["prompt_tokens"] > 0 and metrics["completion_tokens"] > 0
    assert metrics["estimated_cost"] == float(run.cost_usd) and metrics["end"] >= metrics["start"]
    segment = run.sources.first().segments[0][1]
    assert segment not in json.dumps(data["passages"], ensure_ascii=False)
    assert braintrust.requests[0].headers["authorization"] == f"Bearer {KEY}"
    assert reload(run).trace == "sent"


def test_a_removed_quote_is_in_the_check_results(recording, braintrust):
    finished(research=[*RESEARCH[:-1], submit(quote="words that are not there at all")])
    record.sweep()

    assert braintrust.events[0]["metadata"]["checks"][0]["problems"]


@pytest.mark.parametrize("end", ["cancelled", "expired", "failed"])
def test_a_run_that_ends_another_way_is_recorded_too(recording, braintrust, end):
    run_id = create()
    one = worker(plan=[] if end == "failed" else (worker().loop.script["plan"]))
    one.run_once()
    if end == "cancelled":
        post(f"runs/{run_id}/stop")
    if end == "expired":
        states.move(run_id, "expired")

    record.sweep()

    assert [e["metadata"]["status"] for e in braintrust.events] == [end]


def test_an_unfinished_run_waits(recording, braintrust):
    create()
    record.sweep()

    assert not braintrust.requests


def test_a_failure_to_send_is_only_logged_and_tried_again(
    recording, braintrust, caplog, monkeypatch
):
    run = finished()
    braintrust.status = 500

    monkeypatch.setattr(logging.getLogger("chat"), "propagate", True)
    with caplog.at_level(logging.WARNING, "chat.research"):
        record.sweep()

    assert reload(run).trace == "pending" and reload(run).status == "done"
    assert "500" in caplog.text and "question" not in caplog.text and KEY not in caplog.text
    braintrust.status = 200
    record.sweep()
    assert len(braintrust.events) == 1


def test_later_signals_send_the_trace_again(recording, braintrust):
    run = finished()
    record.sweep()

    assert report_context(run.session_id, [run.user_id])  # a follow-up turn reads the report
    ChatMessage.objects.create(
        message_id="f1", session_id=run.session_id, user_id=run.user_id, role="user", content="And?"
    )
    record.sweep()

    assert [e["metadata"]["follow_up"] for e in braintrust.events] == [False, True]


def test_a_follow_up_asked_while_the_record_is_sent_is_not_lost(recording, monkeypatch):
    run = finished()
    events = []

    def answer(request):
        body = json.loads(request.content)
        if request.url.path == "/v1/project":
            return httpx.Response(200, json={"id": "p1"})
        events.extend(body["events"])
        if len(events) == 1:  # the person asks on, before this request is answered
            report_context(run.session_id, [run.user_id])
            ChatMessage.objects.create(
                message_id="f1", session_id=run.session_id, user_id=run.user_id, role="user"
            )
        return httpx.Response(200, json={})

    monkeypatch.setattr(record, "TRANSPORT", httpx.MockTransport(answer))
    record.sweep()
    record.sweep()

    assert [e["metadata"]["follow_up"] for e in events] == [False, True]
    assert reload(run).trace == "sent"


@pytest.mark.parametrize("deleted", [False, True])
def test_a_record_left_half_sent_is_sent_or_taken_back(recording, braintrust, deleted):
    run = finished()
    ResearchRun.objects.update(trace="sending")  # the worker died while sending
    if deleted:
        discard_session(run.session_id)

    record.sweep()

    assert ("_object_delete" in braintrust.events[0]) is deleted
    assert reload(run).trace == ("" if deleted else "sent")


def test_a_deleted_conversation_is_taken_back(recording, braintrust):
    run = finished()
    record.sweep()

    discard_session(run.session_id)
    record.sweep()

    assert braintrust.events[-1] == {"id": str(run.id), "_object_delete": True}
    assert reload(run).trace == "" and not reload(run).plan_proposed and not reload(run).checks


def test_the_worker_records_in_the_background(recording, monkeypatch):
    swept = []
    monkeypatch.setattr(record, "sweep", lambda: swept.append(1))
    one = worker()

    one.record_in_background()
    one.recorder.join(2)
    one.record_in_background()  # not again so soon

    assert swept == [1]


def test_the_export_writes_one_line_a_run(research_on):
    run = queued()
    worker().run_once()
    new_run(user_id="x", session_id="s9", message_id="m9")
    make_run(question="")  # deleted with its conversation
    out = io.StringIO()

    call_command("export_research_runs", stdout=out)

    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [line["status"] for line in lines] == ["done", "planning"]
    assert lines[0]["run_id"] == str(run.id) and lines[0]["report"]["title"]


def test_older_code_can_still_insert_into_the_shared_database():
    """Each column of 0004 that cannot be null keeps a default in Postgres."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' "
            "AND table_name LIKE 'research\\_%%' AND is_nullable = 'NO' AND column_default IS NULL"
        )
        bare = {name for (name,) in cursor.fetchall()}
    new = {"meaning_check", "model", "model_fallback_from", "plan_proposed", "usage", "checks"}
    assert not bare & (new | {"app_version", "trace"})
