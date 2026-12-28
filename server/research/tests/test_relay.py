"""The relay loop: the model's turns answered by a pretend page, everything else real."""

import asyncio
import contextlib
from datetime import timedelta

import pytest
from asgiref.sync import async_to_sync, sync_to_async
from django.utils import timezone

from research import states
from research.agent import ResearchAgent
from research.budget import TokenBudget
from research.loop.base import Limits, Tool, ToolReply
from research.loop.relay import FULL_REPLY, RelayLoop
from research.models import ResearchRelayTurn, ResearchRun
from research.tests.worker_fixtures import FIND, NOTE, PLAN, READ, library, new_run, reload, submit

pytestmark = pytest.mark.django_db

State = ResearchRelayTurn.State
USAGE = {"inputTokens": 1000, "outputTokens": 100, "cachedInputTokens": 400}


@pytest.fixture(autouse=True)
def quick(research_on):
    research_on.DEEP_RESEARCH_POLL_SECONDS = 0.01
    return research_on


def running(**fields) -> ResearchRun:
    now = timezone.now()
    values = {"provider": "wallet", "account": "Claude", "plan": PLAN, **fields}
    return new_run(ResearchRun.Status.RUNNING, started_at=now, page_seen_at=now, **values)


def said(*steps, content="", provider="Claude", usage=USAGE, finish=None) -> dict:
    """An answer of the model, as the page posts it. `steps` are worker_fixtures' tool steps."""
    calls = [
        {"id": f"call_{n}", "name": step["tool"], "arguments": step["input"]}
        for n, step in enumerate(steps)
    ]
    response = {
        "message": {"content": content, "toolCalls": calls},
        "finishReason": finish or ("toolCalls" if calls else "stop"),
        "model": "a-model",
        "provider": provider,
    }
    if usage:
        response["usage"] = usage
    return {"response": response}


class Page:
    """Answers each turn with the next of `answers`: a dict of the row's fields, or an async
    function of the turn. `turns` are the rows it saw."""

    def __init__(self, run, *answers):
        self.run, self.answers, self.turns = run, list(answers), []

    @property
    def messages(self) -> list:
        return [m for turn in self.turns for m in turn.messages_added]

    async def answer(self):
        waiting = ResearchRelayTurn.objects.filter(run_id=self.run.pk, state=State.OPEN)
        while self.answers:
            turn = await sync_to_async(waiting.first)()
            if not turn:
                await asyncio.sleep(0.005)
                continue
            self.turns.append(turn)
            answer = self.answers.pop(0)
            if callable(answer):
                answer = await answer(turn)
            if answer is None:
                return
            row = ResearchRelayTurn.objects.filter(pk=turn.pk)
            await sync_to_async(row.update)(state=State.ANSWERED, **answer)


def with_page(page: Page, work):
    async def go():
        answering = asyncio.create_task(page.answer())
        try:
            return await asyncio.wait_for(work, 10)
        finally:
            answering.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await answering

    return async_to_sync(go)()


def research(run, *answers, should_stop=lambda: False):
    """A research of `run` with the real agent. Returns its result, agent and page."""
    budget = TokenBudget(run)
    loop = RelayLoop(run.pk, run.account, budget)
    agent = ResearchAgent(run, library(), loop, budget)
    page = Page(run, *answers)
    result = with_page(page, agent.research(should_stop))
    return result, agent, page


def one_tool(run, *answers, resume=None, turns=5):
    """The loop alone, with a tool `look` that records its calls."""
    calls = []

    async def look(data):
        calls.append(data)
        return ToolReply("Seen.")

    schema = {"type": "object", "properties": {"at": {"type": "string"}}, "required": ["at"]}
    budget = TokenBudget(run)
    loop = RelayLoop(run.pk, run.account, budget)
    page = Page(run, *answers)
    work = loop.run(
        "System.",
        "Task.",
        [Tool("look", "Look.", schema, look, read_only=True)],
        Limits(turns, run.limit_cost_usd),
        lambda: False,
        budget.on_usage,
        resume,
    )
    return with_page(page, work), calls, page


def look(at="here") -> dict:
    return {"tool": "look", "input": {"at": at}}


def test_whole_loop():
    run = running()

    result, agent, page = research(run, said(FIND, READ), said(NOTE), said(submit()))

    assert result.ended == "stopped"  # nothing is asked after an accepted report
    assert agent.report and agent.report.sources
    first, second, third = page.turns
    assert [m["role"] for m in first.messages_added] == ["system", "user"]
    assert {t["name"] for t in first.tools} >= {"find", "read", "submit_report"}
    assert set(first.tools[0]) == {"name", "description", "inputSchema"}
    assert first.options == {"maxTokens": 64000, "toolChoice": "auto"}
    assert [m["role"] for m in second.messages_added] == ["assistant", "tool", "tool"]
    assert [m["toolCallId"] for m in second.messages_added[1:]] == ["call_0", "call_1"]
    assert len({t.conversation for t in page.turns}) == 1
    saved = reload(run)
    assert saved.usage == {"input": 1800, "output": 300, "cache_write": 0, "cache_read": 1200}
    assert saved.cost_usd == 0 and saved.tool_calls == 2 and len(saved.notes) == 1


def test_a_turn_ended_without_a_report_is_told_to_go_on():
    run = running()

    result, agent, page = research(run, said(content="Done."), said(content="Done."), said())

    assert result.ended == "end_turn" and not agent.report
    assert [m["role"] for m in page.turns[1].messages_added] == ["assistant", "user"]


def test_stop_while_answering():
    run = running()
    stopped = []

    async def stop(turn):
        await sync_to_async(states.stop)(run.pk)
        stopped.append(True)

    result, _, page = research(run, stop, should_stop=lambda: bool(stopped))

    assert result.ended == "stopped"
    turn = ResearchRelayTurn.objects.get(pk=page.turns[0].pk)
    assert turn.state == State.CANCELLED


def test_a_deleted_run_stops_the_loop():
    run = running()

    async def delete(turn):
        await sync_to_async(states.discard)(run.pk)

    result, calls, _ = one_tool(run, delete)

    assert result.ended == "stopped" and not calls
    assert not ResearchRelayTurn.objects.exists()


def test_long_answer_is_not_page_gone(quick):
    quick.DEEP_RESEARCH_WALLET_PAGE_WAIT_SECONDS = 1
    run = running()
    rows = ResearchRun.objects.filter(pk=run.pk)

    async def slowly(turn):
        for _ in range(6):  # longer than the wait, saying it is there
            await asyncio.sleep(0.25)
            await sync_to_async(rows.update)(page_seen_at=timezone.now())
        return said(content="At last.")

    result, _, _ = one_tool(run, slowly)

    assert (result.ended, result.text) == ("end_turn", "At last.")


def test_page_gone(quick):
    run = running()
    long_ago = timezone.now() - timedelta(seconds=quick.DEEP_RESEARCH_WALLET_PAGE_WAIT_SECONDS)
    ResearchRun.objects.filter(pk=run.pk).update(page_seen_at=long_ago, started_at=long_ago)

    result, _, _ = one_tool(run)

    assert result.ended == states.PAGE_GONE
    assert ResearchRelayTurn.objects.get().state == State.CANCELLED


def test_token_limit(quick):
    quick.DEEP_RESEARCH_WALLET_MAX_TOKENS = 1000
    run = running()

    result, calls, page = one_tool(run, said(look()), said(look()))

    # The answer that reached the limit still has its tools run; no further turn is asked
    assert result.ended == states.WALLET_LIMIT
    assert len(calls) == 1 and len(page.turns) == 1


def test_token_limit_refuses_research_before_the_report(quick):
    quick.DEEP_RESEARCH_WALLET_MAX_TOKENS = 200_000
    run = running()
    big = {"inputTokens": 150_000, "outputTokens": 100}

    _, agent, page = research(run, said(FIND, usage=big), said(content="."), said(), said())

    assert agent.limit_hit == states.WALLET_LIMIT
    assert page.messages[3]["content"].startswith("Error: The research limit is reached.")


def test_token_limit_holds_without_a_usage(quick):
    quick.DEEP_RESEARCH_WALLET_MAX_TOKENS = 50
    run = running()

    result, _, _ = one_tool(run, said(look("x" * 400), usage=None))

    assert result.ended == states.WALLET_LIMIT
    assert reload(run).usage["output"] > 50


@pytest.mark.parametrize(
    "code,ended",
    [
        ("site_daily_limit", states.WALLET_LIMIT),
        ("account_limit", states.WALLET_LIMIT),
        ("account_no_credit", states.WALLET_ERROR),
    ],
)
def test_the_wallets_error_ends_the_loop(code, ended):
    result, _, _ = one_tool(running(), {"error": {"code": code}})

    assert result.ended == ended


def test_conversation_limit(quick):
    quick.DEEP_RESEARCH_WALLET_MAX_CONVERSATION_CHARS = 100
    run = running()

    answers = [said(FIND), said(NOTE, FIND), said(submit()), said()]

    _, agent, page = research(run, *answers)

    assert agent.limit_hit == states.WALLET_LIMIT
    assert {"role": "user", "content": FULL_REPLY} in page.turns[1].messages_added
    found, noted, refused, *_ = [m for m in page.messages if m["role"] == "tool"]
    assert found["content"].startswith("Error: The research limit is reached.")
    assert noted["content"] == "Saved."  # notes and the report go on
    assert refused["content"] == found["content"]
    assert sum(m["content"] == FULL_REPLY for m in page.messages) == 1
    assert reload(run).tool_calls == 0


def test_bad_tool_input():
    wrong = [look(7), {"tool": "look", "input": {}}, {"tool": "shell", "input": {}}]

    result, calls, page = one_tool(running(), said(*wrong), said(content="Sorry."))

    assert result.ended == "end_turn" and not calls
    replies = [m["content"] for m in page.messages if m["role"] == "tool"]
    assert replies[0].startswith("Error: Invalid input at $.at:")
    assert replies[1].startswith("Error: Invalid input at $:")
    assert replies[2] == "Error: There is no such tool."


def test_a_failing_tool_is_told_to_the_model():
    run = running()
    budget = TokenBudget(run)

    async def broken(data):
        raise RuntimeError("secret words")

    page = Page(run, said(look()), said())
    work = RelayLoop(run.pk, run.account, budget).run(
        "System.",
        "Task.",
        [Tool("look", "Look.", {"type": "object"}, broken)],
        Limits(3, run.limit_cost_usd),
        lambda: False,
        budget.on_usage,
    )
    with_page(page, work)

    assert page.messages[-1]["content"] == "Error: The tool failed."


def test_account_changed():
    run = running()

    result, calls, _ = one_tool(run, said(look(), provider="OpenAI"))

    assert result.ended == states.WALLET_ERROR and not calls
    assert reload(run).usage["output"] == 100  # it was paid for


def test_max_turns():
    result, calls, _ = one_tool(running(), said(look()), said(look()), turns=2)

    assert result.ended == "max_turns" and len(calls) == 2
