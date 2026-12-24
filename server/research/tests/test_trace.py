"""The process of a recorded run, a row for each turn, tool call, compaction and model loop.
No model and no network: the loops are fakes. Its spans are in test_trace_spans.py."""

import io
import json
import logging
import time
from datetime import timedelta
from decimal import Decimal

import pytest
from asgiref.sync import async_to_sync, sync_to_async
from claude_agent_sdk import (
    AssistantMessage,
    ResultMessage,
    SystemMessage,
    TextBlock,
    ThinkingBlock,
    ToolUseBlock,
)
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from chat.models import ChatMessage
from research import trace
from research.budget import price
from research.loop.base import Limits, Tool, ToolReply, Usage
from research.loop.claude_sdk import ClaudeSDKLoop
from research.loop.scripted import ScriptedLoop
from research.models import ResearchRun, ResearchTrace
from research.tests.conftest import BRAINTRUST_KEY
from research.tests.helpers import make_run
from research.tests.test_lead_model import OPUS, SONNET, Loop
from research.tests.test_loop import END, START, FakeClient, event
from research.tests.test_record import finished
from research.tests.worker_fixtures import (
    FIND,
    MODEL,
    RESEARCH,
    library,
    queued,
    reload,
    submit,
    worker,
)
from research.worker import Worker

pytestmark = pytest.mark.django_db


def rows(run, **where):
    return list(ResearchTrace.objects.filter(run=run, **where).order_by("seq"))


def recorded(**fields):
    """A queued run that is to be recorded."""
    return queued(trace="pending", **fields)


def researched(*steps, run=None):
    run = run or recorded()
    worker(research=list(steps) or RESEARCH).run_once()
    return reload(run)


def test_nothing_is_written_when_recording_is_off(research_on):
    run = finished()

    assert run.status == "done" and run.trace_seq == 0
    assert not ResearchTrace.objects.exists()


def test_a_run_not_marked_keeps_its_loop_as_it_is():
    loop = ScriptedLoop({"research": []}, MODEL)

    assert trace.traced(loop, make_run(), "research") is loop


def test_both_stages_are_written_in_one_numbering(recording):
    run = finished()

    all_rows = rows(run)
    assert [r.seq for r in all_rows] == list(range(1, len(all_rows) + 1))
    assert run.trace_seq == len(all_rows)
    plan = [(r.kind, r.name) for r in rows(run, stage="plan")]
    assert plan == [("turn", run.model), ("tool", "submit_plan"), ("loop", run.model)]
    research = rows(run, stage="research")
    assert [r.name for r in research if r.kind == "tool"] == [
        "find",
        "read",
        "note",
        "submit_report",
    ]
    assert len([r for r in research if r.kind == "turn"]) == 4
    assert research[-1].kind == "loop" and {r.attempt for r in all_rows} == {1}
    loop = research[-1].data
    assert loop["ended"] in ("stopped", "end_turn") and loop["effort"] == "high"
    assert loop["limits"]["max_turns"] == run.limit_tool_calls + 20


def test_a_turn_has_its_time_tokens_cost_and_tools(recording):
    usage = {"input_tokens": 10, "output_tokens": 20, "cache_read_tokens": 30}
    run = researched({**FIND, "usage": usage, "sleep": 0.05, "text": "Looking."}, submit())

    turn = rows(run, kind="turn")[0]
    assert (turn.ended_at - turn.started_at).total_seconds() >= 0.05
    assert turn.tokens == {"input": 10, "output": 20, "cache_write": 0, "cache_read": 30}
    assert turn.cost_usd == price(MODEL, Usage(10, 20, 0, 30))
    assert turn.data["stop_reason"] == "tool_use" and turn.data["text"] == "Looking."
    assert [t["name"] for t in turn.data["tools"]] == ["find"]
    assert turn.data["message_id"] and turn.data["model"] == MODEL


def test_a_tool_row_has_the_whole_input_and_the_answer_cut(recording, monkeypatch):
    monkeypatch.setattr(trace, "ANSWER_CHARS", 30)
    run = researched(FIND, {"tool": "read", "input": {"ref": "Nowhere 1"}}, submit())

    find, read, sent = rows(run, kind="tool")
    assert find.data["input"] == {"query": "evening Shema"}
    assert len(find.data["output"]) == 30 < find.data["output_chars"]
    assert find.data["is_error"] is False and read.data["is_error"] is True
    assert find.ended_at >= find.started_at
    assert sent.data["input"] == submit()["input"]
    searches = {s["name"]: s for s in find.data["searches"]}
    assert set(searches) == {"words", "meaning"}
    assert searches["words"]["hits"] == 1 and searches["meaning"]["hits"] == 0
    assert all(s["seconds"] >= 0 for s in searches.values())


def test_a_search_that_fails_is_timed_too(recording, sefaria_tools):
    sefaria_tools.meaning = 500
    run = researched(FIND, submit())

    searches = {s["name"]: s for s in rows(run, kind="tool")[0].data["searches"]}
    assert searches["meaning"]["failed"] == "HTTPStatusError" and "hits" not in searches["meaning"]


def test_a_failing_write_does_not_harm_the_run(recording, monkeypatch, caplog):
    def fail(**kwargs):
        raise DatabaseError("evening Shema")

    monkeypatch.setattr(ResearchTrace.objects, "create", fail)
    monkeypatch.setattr(logging.getLogger("chat"), "propagate", True)

    with caplog.at_level(logging.WARNING, "chat.research"):
        run = researched()

    assert run.status == "done" and run.report["title"] and run.tool_calls == 2
    assert not ResearchTrace.objects.exists()
    assert "trace error=DatabaseError" in caplog.text and "Shema" not in caplog.text


def test_writing_a_row_does_not_hold_up_the_call(recording, monkeypatch):
    """The call has answered before anything is written, so a stop cannot take it back."""
    order = []
    real = trace._insert

    def insert(*args):
        order.append("written")
        return real(*args)

    async def answer(data):
        return ToolReply("ok")

    monkeypatch.setattr(trace, "_insert", insert)
    one = trace.Trace(recorded(), "research")

    async def go():
        tool = one.wrap(Tool("t", "", {}, answer))
        await tool.run({})
        order.append("answered")
        await one.flush()

    async_to_sync(go)()

    assert order == ["answered", "written"]


def written_alone(run, caplog, monkeypatch):
    """One row written and flushed for `run`: the seconds the flush took."""
    one = trace.Trace(run, "plan")
    monkeypatch.setattr(logging.getLogger("chat"), "propagate", True)

    async def go():
        now = timezone.now()
        one.add("tool", "look_find", now, now, {"input": {}})
        started = time.monotonic()
        await one.flush()
        took = time.monotonic() - started
        await one._last
        return took

    with caplog.at_level(logging.WARNING, "chat.research"):
        return async_to_sync(go)()


def test_a_slow_write_does_not_hold_up_the_run_and_its_row_is_still_sent(
    recording, monkeypatch, caplog
):
    real = trace._insert

    def slow(*args):
        time.sleep(1)
        real(*args)

    monkeypatch.setattr(trace, "_insert", slow)
    monkeypatch.setattr(trace, "FLUSH_SECONDS", 0.1, raising=False)
    run = make_run(trace="sent", status="done")

    assert written_alone(run, caplog, monkeypatch) < 0.8
    assert "trace error=TimeoutError" in caplog.text
    assert rows(run) and reload(run).trace == "pending"


@pytest.mark.skipif(connection.vendor != "postgresql", reason="Postgres only")
def test_the_database_cuts_off_a_write_that_stalls(recording, monkeypatch, caplog):
    """Heartbeats and events share the writer's thread and wait for its lock on the run."""

    def stall(**kwargs):
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_sleep(3)")

    monkeypatch.setattr(ResearchTrace.objects, "create", stall)
    monkeypatch.setattr(trace, "STATEMENT_MS", 100, raising=False)
    run = make_run(trace="sent", status="done")

    assert written_alone(run, caplog, monkeypatch) < 2
    assert "trace error=OperationalError" in caplog.text
    assert reload(run).trace == "sent" and not rows(run)


def test_a_crash_and_a_second_attempt_go_on_numbering(recording):
    def crash():
        raise DatabaseError("gone")

    async def fail():
        await sync_to_async(crash)()

    run = recorded()
    with pytest.raises(DatabaseError):
        worker(research=[FIND, {"call": fail}]).run_once()
    first = rows(run)
    ResearchRun.objects.update(lease_expires_at=timezone.now() - timedelta(seconds=1))

    run = researched(run=run)

    assert run.status == "done" and run.attempt == 2
    assert first and {r.attempt for r in first} == {1}
    assert [r.seq for r in rows(run)] == list(range(1, run.trace_seq + 1))
    assert {r.attempt for r in rows(run)[len(first) :]} == {2}


def test_a_fallback_is_two_loops(recording, settings):
    settings.DEEP_RESEARCH_MODEL_CHOICES = [OPUS, SONNET]
    loop = Loop()
    loop.refuses = True
    run = recorded(model=OPUS)

    Worker(loop, library).run_once()

    loops = rows(run, kind="loop")
    assert [r.name for r in loops] == [OPUS, SONNET]
    assert loops[0].data["api_status"] == 400 and loops[0].data["ended"] == "error"
    assert {r.data["model"] for r in rows(run, kind="turn")} == {SONNET}


def test_a_reminder_to_go_on_and_a_compaction_are_written(recording):
    run = researched(FIND, {"end_turn": True}, {"compact": 300_000}, submit())

    (loop,) = rows(run, kind="loop")
    assert loop.data["go_on"] == 1
    (cut,) = rows(run, kind="compaction")
    assert cut.data["tokens_before"] == 300_000
    assert cut.tokens["cache_read"] == 300_000
    assert cut.cost_usd == price(MODEL, Usage(0, 16_000, 0, 300_000))


def assistant(*blocks, message_id="m1"):
    return AssistantMessage(content=list(blocks), model=MODEL, message_id=message_id)


def claude_run(messages, hang=False, should_stop=lambda: False):
    run = make_run(trace="pending")
    loop = trace.traced(ClaudeSDKLoop(MODEL, FakeClient(messages, hang)), run, "research")

    async def nothing(*args):
        pass

    async def go():
        return await loop.run("System.", "Task.", [], Limits(5, Decimal(1)), should_stop, nothing)

    return async_to_sync(go)(), run


def test_what_the_api_says_of_a_message_is_written():
    usage = {
        "input_tokens": 5,
        "output_tokens": 1,
        "cache_creation_input_tokens": 700,
        "cache_creation": {"ephemeral_5m_input_tokens": 300, "ephemeral_1h_input_tokens": 400},
    }
    compacted = SystemMessage(
        subtype="compact_boundary",
        data={"compact_metadata": {"pre_tokens": 330_000, "post_tokens": 57_000}},
    )
    result, run = claude_run(
        [
            event("message_start", message={"id": "m1", "model": MODEL, "usage": usage}),
            assistant(ThinkingBlock("Weighing it.", "sig")),
            assistant(TextBlock("I will read.")),
            assistant(ToolUseBlock("t1", "mcp__research__read", {"ref": "Berakhot 2a"})),
            event("message_delta", delta={"stop_reason": "tool_use"}, usage={"output_tokens": 90}),
            event("message_stop"),
            compacted,
            ResultMessage("success", 1, 1, False, 1, "s", total_cost_usd=0.25),
        ]
    )

    turn, cut, loop = rows(run)
    assert turn.tokens == {
        "input": 5,
        "output": 90,
        "cache_write": 700,
        "cache_read": 0,
        "cache_write_5m": 300,
        "cache_write_1h": 400,
    }
    assert turn.data["stop_reason"] == "tool_use"
    assert turn.data["thinking"] == "Weighing it." and turn.data["text"] == "I will read."
    assert turn.data["tools"][0]["name"] == "read"
    assert (cut.data["tokens_before"], cut.data["tokens_after"]) == (330_000, 57_000)
    assert loop.data["provider_cost_usd"] == 0.25 and loop.data["ended"] == "end_turn"


def test_a_message_cut_off_is_written_with_the_estimate():
    written = event("content_block_delta", delta={"type": "text_delta", "text": "x" * 400})
    asked = []

    def stop():
        asked.append(1)
        return len(asked) > 5

    result, run = claude_run([START, written], hang=True, should_stop=stop)

    turn = rows(run, kind="turn")[0]
    assert result.ended == "stopped"
    assert turn.tokens["output"] == 200 and turn.data["estimated"] is True


def test_a_refusal_has_its_category():
    delta = event("message_delta", delta={"stop_details": {"category": "cyber"}}, usage={})
    refused = ResultMessage("success", 1, 1, False, 1, "s", stop_reason="refusal")

    _, run = claude_run([START, delta, END, refused])

    (loop,) = rows(run, kind="loop")
    assert loop.data["ended"] == "refused" and loop.data["refusal"] == "cyber"


def test_a_stopped_plan_already_sent_is_sent_again_with_its_rows(recording, braintrust):
    run = make_run(trace="sent")
    one = trace.Trace(run, "plan")
    ResearchRun.objects.update(status="cancelled")

    async def write():
        now = timezone.now()
        one.add("tool", "look_find", now, now, {"input": {}})
        await one.flush()

    async_to_sync(write)()

    assert reload(run).trace == "pending"


def old(run):
    ResearchRun.objects.filter(pk=run.pk).update(created_at=timezone.now() - timedelta(days=100))


def test_the_purge_removes_the_rows(research_on):
    run = researched()
    old(run)

    call_command("purge_research", stdout=io.StringIO())

    assert not ResearchRun.objects.exists() and not ResearchTrace.objects.exists()


@pytest.mark.skipif(connection.vendor != "postgresql", reason="Postgres only")
def test_older_code_can_delete_a_run_that_has_rows(recording):
    run = researched()
    assert rows(run)

    with connection.cursor() as cursor, transaction.atomic():
        for table in ("research_researchevent", "research_researchsource"):
            cursor.execute(f"DELETE FROM {table}")  # as older code's cascade does
        cursor.execute("DELETE FROM research_researchrun")
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")

    assert not ResearchTrace.objects.exists()


def test_no_key_is_in_a_row(recording, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "an-anthropic-test-key")
    finished()

    held = json.dumps(list(ResearchTrace.objects.values_list("data", flat=True)))
    assert BRAINTRUST_KEY not in held and "an-anthropic-test-key" not in held


def test_a_recorded_run_asks_for_its_thinking_and_no_other_does():
    asked = []
    for mark in ("pending", ""):
        client = FakeClient([])
        loop = trace.traced(ClaudeSDKLoop(MODEL, client), make_run(trace=mark), "research")

        async def go(loop=loop):
            await loop.run("S.", "T.", [], Limits(5, Decimal(1)), lambda: False, None)

        async_to_sync(go)()
        asked.append(client.options.thinking)

    assert asked == [{"type": "adaptive", "display": "summarized"}, {"type": "adaptive"}]


SUMMARY = "A summary of the reasoning"


def test_the_thinking_reaches_only_the_turn_row(recording, caplog, monkeypatch):
    client = FakeClient(
        [
            START,
            event("content_block_delta", delta={"type": "thinking_delta", "thinking": SUMMARY}),
            assistant(ThinkingBlock(SUMMARY, "sig")),
            assistant(TextBlock("I stop here.")),
            END,
            event("message_stop"),
            ResultMessage("success", 1, 1, False, 1, "s"),
        ]
    )
    results = []
    real = ClaudeSDKLoop.run

    async def run_and_keep(self, *args, **kwargs):
        results.append(await real(self, *args, **kwargs))
        return results[-1]

    monkeypatch.setattr(ClaudeSDKLoop, "run", run_and_keep)
    monkeypatch.setattr(logging.getLogger("chat"), "propagate", True)
    run = recorded()

    with caplog.at_level(logging.DEBUG):
        Worker(ClaudeSDKLoop(MODEL, client), library).run_once()

    run = reload(run)
    assert rows(run, kind="turn")[0].data["thinking"] == SUMMARY
    elsewhere = [
        caplog.text,
        [r.text for r in results],
        list(run.events.values("args")),
        list(ChatMessage.objects.values("content")),
        [run.report, run.notes, run.checks],
        list(ResearchTrace.objects.exclude(kind="turn").values("data")),
    ]
    assert results and SUMMARY not in str(elsewhere)


@pytest.mark.parametrize("summary", ["", "x" * 400])
def test_a_cut_off_message_counts_its_summary_once(summary):
    """The thinking block repeats what was streamed: only the stream is counted. With no
    summary the estimate is what it was."""
    delta = event("content_block_delta", delta={"type": "thinking_delta", "thinking": summary})
    signed = event("content_block_delta", delta={"type": "signature_delta", "signature": "s" * 99})
    asked = []

    def stop():
        asked.append(1)
        return len(asked) > 7

    block = assistant(ThinkingBlock(summary, "sig"))
    result, run = claude_run([START, delta, signed, block], hang=True, should_stop=stop)

    (turn,) = rows(run, kind="turn")
    assert result.ended == "stopped" and result.text == ""
    assert turn.tokens["output"] == max(1, len(summary) // 2)
    assert turn.data["thinking"] == summary
