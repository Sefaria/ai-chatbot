"""An empty final answer is never saved or shown as empty: the turn falls back to the error message.

Restored from the deleted profile-used tests, which were the only ones covering this path."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from chat.V2.agent.contracts import ConversationMessage, MessageContext
from chat.V2.agent.response_link_validator import LinkValidationResult
from chat.V2.agent.sdk_runner import SDKRunResult
from chat.V2.agent.turn_orchestrator import TurnOrchestrator
from chat.V2.prompts.prompt_fragments import ERROR_FALLBACK_MESSAGE


def make_orchestrator(final_text):
    runner = MagicMock()
    runner.run = AsyncMock(
        return_value=SDKRunResult(
            final_text=final_text, trace_id="t", llm_call_count=1, usage=None, total_cost_usd=None
        )
    )
    gate = MagicMock()
    gate.run_guardrail = AsyncMock(return_value=None)
    router = MagicMock()
    router.run_router = AsyncMock(side_effect=lambda span, msg, msgs: (None, "r", msgs))
    prompts = MagicMock()
    prompts.get_core_prompt.return_value = SimpleNamespace(text="CORE", prompt_id="p", version="1")
    options = MagicMock()
    options.build.return_value = (MagicMock(), True)
    tool_runtime = MagicMock()
    tool_runtime.build_sdk_tools.return_value = []
    return TurnOrchestrator(
        model="m",
        mcp_server_name="srv",
        prompt_service=prompts,
        create_mcp_server=MagicMock(),
        tool_runtime=tool_runtime,
        options_builder=options,
        sdk_runner=runner,
        guardrail_gate=gate,
        router=router,
        trace_logger=MagicMock(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("final_text", ["", "   \n  "])
async def test_an_empty_answer_falls_back_to_the_error_message(final_text):
    validator = MagicMock()
    validator.validate_response = AsyncMock(return_value=LinkValidationResult(issues=[]))
    with (
        patch("chat.V2.agent.turn_orchestrator.ResponseLinkValidator", return_value=validator),
        patch("chat.V2.agent.turn_orchestrator.current_span", return_value=MagicMock()),
    ):
        response = await make_orchestrator(final_text).run_turn(
            messages=[ConversationMessage("user", "hi")],
            core_prompt_id=None,
            on_progress=None,
            context=MessageContext(),
        )
    assert response.content == ERROR_FALLBACK_MESSAGE
