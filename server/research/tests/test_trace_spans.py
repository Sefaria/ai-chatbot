"""The process of a run as child spans of its trace, its export, and taking it back when a
conversation is deleted. Braintrust is a fake: nothing leaves."""

import io
import json
from decimal import Decimal

import httpx
import pytest
from asgiref.sync import sync_to_async
from django.core.management import call_command

from research import record
from research.history import discard_session
from research.models import ResearchRun, ResearchTrace
from research.tests.test_record import finished
from research.tests.test_trace import old, recorded, researched
from research.tests.worker_fixtures import FIND, READ, queued, reload, submit

pytestmark = pytest.mark.django_db


def spans(braintrust):
    """The spans as Braintrust holds them: the last event of an id wins."""
    held = {}
    for one in braintrust.events:
        if one.get("_object_delete"):
            held.pop(one["id"], None)
        else:
            held[one["id"]] = one
    return held


def test_each_row_is_a_child_span_of_the_runs_trace(recording, braintrust):
    run = finished()

    record.sweep()

    held = spans(braintrust)
    root = held.pop(str(run.id))
    assert root["root_span_id"] == str(run.id) and "span_parents" not in root
    assert set(held) == {f"{run.id}-{n}" for n in range(1, run.trace_seq + 1)}
    for span_id, span in held.items():
        assert span["span_id"] == span_id and span["root_span_id"] == str(run.id)
        metrics = span["metrics"]
        assert metrics["end"] >= metrics["start"]
    by_type = {}
    for span in held.values():
        by_type.setdefault(span["span_attributes"]["type"], []).append(span)
    assert set(by_type) == {"llm", "tool", "task"}
    turns = {s["id"]: s for s in by_type["llm"]}
    for span in by_type["llm"] + by_type["task"]:
        assert span["span_parents"] == [str(run.id)]
    for span in by_type["tool"]:
        (parent,) = span["span_parents"]
        called = [t["name"] for t in turns[parent]["output"]["tools"]]
        assert span["span_attributes"]["name"] in called
    find = next(s for s in by_type["tool"] if s["span_attributes"]["name"] == "find")
    assert find["input"] == {"query": "evening Shema"} and find["output"]
    turn = by_type["llm"][0]
    assert turn["metrics"]["prompt_tokens"] == 100
    assert turn["metrics"]["completion_tokens"] == 50
    assert turn["metrics"]["prompt_cached_tokens"] == 0
    assert turn["metrics"]["estimated_cost"] > 0


def test_the_traces_totals_are_the_runs(recording, braintrust):
    """Braintrust adds up every span, so the root holds only what no child does."""
    run = finished()
    ResearchRun.objects.update(cost_usd=run.cost_usd + Decimal("0.5"))  # the guardrail's

    record.sweep()

    every = spans(braintrust).values()
    cost = sum(s["metrics"].get("estimated_cost", 0) for s in every)
    assert cost == pytest.approx(float(run.cost_usd) + 0.5)
    output = sum(s["metrics"].get("completion_tokens", 0) for s in every)
    assert output == run.usage["output"]
    root = spans(braintrust)[str(run.id)]
    assert root["metadata"]["tokens"] == run.usage
    assert root["metadata"]["cost_usd"] == pytest.approx(float(run.cost_usd) + 0.5)


def test_sending_again_replaces(recording, braintrust):
    run = finished()
    record.sweep()
    first = [e["id"] for e in braintrust.events]

    record.changed(ResearchRun.objects.filter(pk=run.pk))
    record.sweep()

    assert [e["id"] for e in braintrust.events] == first * 2


def test_spans_are_sent_in_batches(recording, braintrust, monkeypatch):
    finished()
    monkeypatch.setattr(record, "BATCH_BYTES", 3000)

    record.sweep()

    sent = [r for r in braintrust.requests if r.url.path.endswith("/insert")]
    assert len(sent) > 2
    for request in sent:
        assert len(request.content) <= 3200 or len(json.loads(request.content)["events"]) == 1


def deletes(braintrust):
    return {e["id"] for e in braintrust.events if e.get("_object_delete")}


def test_a_deleted_conversation_takes_its_rows_and_spans(recording, braintrust):
    run = finished()
    record.sweep()
    ids = set(spans(braintrust))
    assert len(ids) > 5 and str(run.id) in ids

    discard_session(run.session_id)

    assert not ResearchTrace.objects.exists()
    record.sweep()
    assert deletes(braintrust) == ids and not spans(braintrust)
    assert (reload(run).trace, reload(run).trace_seq) == ("", 0)


def test_a_failure_to_take_spans_back_is_tried_again(recording, braintrust):
    run = finished()
    record.sweep()
    discard_session(run.session_id)
    braintrust.status = 500
    record.sweep()
    assert reload(run).trace == "delete" and reload(run).trace_seq > 0

    braintrust.status = 200
    record.sweep()

    assert not spans(braintrust) and reload(run).trace == ""


def test_nothing_is_written_of_a_run_deleted_while_it_runs(recording, braintrust):
    run = recorded()

    async def delete():
        await sync_to_async(discard_session)(run.session_id)

    run = researched(FIND, {"call": delete}, READ, submit(), run=run)

    assert run.question == "" and not ResearchTrace.objects.exists()
    seq = run.trace_seq
    record.sweep()
    assert {f"{run.id}-{n}" for n in range(1, seq + 1)} <= deletes(braintrust)


def test_a_conversation_deleted_by_older_code_is_cleaned_up(recording, braintrust):
    """Every preview shares one database: older code empties the run and knows no rows."""
    run = finished()
    record.sweep()
    ids = set(spans(braintrust))
    ResearchRun.objects.update(question="", trace="")  # as its sweep leaves it: root only

    record.sweep()

    assert not ResearchTrace.objects.exists() and not spans(braintrust)
    assert ids <= deletes(braintrust) and reload(run).trace_seq == 0


def test_a_delete_during_a_send_stops_it_and_takes_all_back(recording, monkeypatch):
    run = finished()
    monkeypatch.setattr(record, "BATCH_BYTES", 1)
    events = []

    def answer(request):
        body = json.loads(request.content)
        if request.url.path == "/v1/project":
            return httpx.Response(200, json={"id": "p1"})
        events.extend(body["events"])
        if len(events) == 2:
            discard_session(run.session_id)
        return httpx.Response(200, json={})

    monkeypatch.setattr(record, "TRANSPORT", httpx.MockTransport(answer))
    record.sweep()
    assert len(events) == 2 and reload(run).trace == "delete"
    record.sweep()

    assert {e["id"] for e in events[:2]} <= {e["id"] for e in events if "_object_delete" in e}


def overtaken(braintrust, monkeypatch, before=lambda: None, lost=False):
    """While the first insert is on its way: `before`, and another worker's whole sweep. It
    lands after theirs; `lost`, its answer never arrives."""
    first = [True]

    def answer(request):
        if not (request.url.path.endswith("/insert") and first):
            return braintrust(request)
        first.clear()
        before()
        record.sweep()
        response = braintrust(request)
        if lost:
            raise httpx.ReadTimeout("late", request=request)
        return response

    monkeypatch.setattr(record, "TRANSPORT", httpx.MockTransport(answer))
    record.sweep()


@pytest.mark.parametrize("lost", [False, True], ids=["answered", "answer lost"])
def test_spans_that_land_after_another_worker_took_the_run_back_do_not_stay(
    recording, braintrust, monkeypatch, lost
):
    run = finished()

    overtaken(braintrust, monkeypatch, lambda: discard_session(run.session_id), lost)
    record.sweep()

    assert not spans(braintrust)
    assert (reload(run).trace, reload(run).trace_seq) == ("", 0)


def test_a_record_that_another_worker_also_sent_is_kept(recording, braintrust, monkeypatch):
    run = finished()

    overtaken(braintrust, monkeypatch)
    record.sweep()

    assert str(run.id) in spans(braintrust) and not deletes(braintrust)
    assert reload(run).trace == "sent" and ResearchTrace.objects.exists()


def test_the_purge_keeps_a_run_whose_spans_wait_to_be_taken_back(recording, braintrust):
    run = researched()
    discard_session(run.session_id)
    old(run)

    call_command("purge_research", stdout=io.StringIO())
    record.sweep()

    assert deletes(braintrust)
    call_command("purge_research", stdout=io.StringIO())
    assert not ResearchRun.objects.exists()


def test_the_export_holds_the_traces(research_on):
    run = queued(trace="pending")
    run = researched(run=run)

    out, short = io.StringIO(), io.StringIO()
    call_command("export_research_runs", stdout=out)
    call_command("export_research_runs", "--no-trace", stdout=short)

    (line,) = [json.loads(x) for x in out.getvalue().splitlines()]
    assert [r["seq"] for r in line["trace"]] == list(range(1, run.trace_seq + 1))
    assert set(line["trace"][0]) == set(
        "seq attempt stage kind name started_at ended_at data tokens cost_usd".split()
    )
    assert "trace" not in json.loads(short.getvalue())
