"""Guardrail and router run concurrently inside TurnOrchestrator.run_turn."""

import asyncio
from unittest.mock import MagicMock

import pytest

from chat.V2.agent.contracts import ConversationMessage
from chat.V2.agent.turn_orchestrator import TurnOrchestrator


class _Stop(Exception):
    """Raised by the prompt service to end run_turn right after the router."""


def _build(guardrail, router):
    prompt_service = MagicMock()
    prompt_service.get_core_prompt.side_effect = _Stop()
    return TurnOrchestrator(
        model="m",
        mcp_server_name="s",
        prompt_service=prompt_service,
        create_mcp_server=MagicMock(),
        tool_runtime=MagicMock(),
        options_builder=MagicMock(),
        sdk_runner=MagicMock(),
        guardrail_gate=MagicMock(run_guardrail=guardrail),
        router=MagicMock(run_router=router),
        trace_logger=MagicMock(),
    )


def _run(orchestrator):
    return orchestrator.run_turn(
        messages=[ConversationMessage(role="user", content="hi")],
        core_prompt_id="core",
        on_progress=None,
        context=MagicMock(),
    )


@pytest.mark.asyncio
async def test_both_start_before_either_finishes():
    guardrail_started, router_started = asyncio.Event(), asyncio.Event()

    async def guardrail(**_):
        guardrail_started.set()
        await asyncio.wait_for(router_started.wait(), timeout=2)
        return None

    async def router(bt_span, text, messages):
        router_started.set()
        await asyncio.wait_for(guardrail_started.wait(), timeout=2)
        return None, "discovery", messages

    with pytest.raises(_Stop):
        await _run(_build(guardrail, router))


@pytest.mark.asyncio
async def test_blocked_returns_guardrail_response_and_discards_router():
    blocked = object()
    router_calls = []

    async def guardrail(**_):
        return blocked

    async def router(bt_span, text, messages):
        router_calls.append(text)
        await asyncio.sleep(10)
        return "other", "x", messages

    assert await _run(_build(guardrail, router)) is blocked


@pytest.mark.asyncio
async def test_allowed_uses_router_result():
    async def guardrail(**_):
        return None

    async def router(bt_span, text, messages):
        return "routed", "discovery", messages

    orchestrator = _build(guardrail, router)
    with pytest.raises(_Stop):
        await _run(orchestrator)
    # The prompt service is reached only after the router resolved.
    assert orchestrator.prompt_service.get_core_prompt.called
