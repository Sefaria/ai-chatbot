"""The system prompt must be byte-stable across turns so prompt caching can hit."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from claude_agent_sdk import ClaudeAgentOptions

from chat.V2.agent.contracts import ConversationMessage, MessageContext
from chat.V2.agent.prompt_pipeline import build_turn_prompt
from chat.V2.agent.sdk_options_builder import SDKOptionsBuilder
from chat.V2.agent.sdk_runner import SDKRunResult
from chat.V2.agent.turn_orchestrator import TurnOrchestrator

CORE = "You are the Sefaria assistant."


def _turn(text, summary=None, page_url=None):
    return build_turn_prompt(
        messages=[ConversationMessage(role="user", content=text)],
        core_prompt=CORE,
        context=MessageContext(summary_text=summary, page_url=page_url),
    )


def test_system_prompt_identical_across_turns():
    first = _turn("hello")
    second = _turn(
        "what is Genesis 1:1?", summary="earlier talk", page_url="https://www.sefaria.org/Genesis.1"
    )
    assert first.system_prompt == second.system_prompt == CORE


def test_per_turn_text_goes_in_user_prompt():
    result = _turn(
        "what is Genesis 1:1?", summary="earlier talk", page_url="https://www.sefaria.org/Genesis.1"
    )
    assert "earlier talk" in result.user_prompt
    assert "https://www.sefaria.org/Genesis.1" in result.user_prompt
    assert "what is Genesis 1:1?" in result.user_prompt
    for per_turn in ("earlier talk", "https://www.sefaria.org/Genesis.1", "Genesis 1:1"):
        assert per_turn not in result.system_prompt
    assert result.summary_included is True


def test_full_prompt_is_core_plus_user_prompt():
    result = _turn("hi", summary="s")
    assert result.full_prompt.startswith(CORE)
    assert result.full_prompt.endswith(result.user_prompt)


# The orchestrator hands the system prompt and the prompt text to the SDK correctly.


class _OptionsWithoutSystemPrompt:
    """An SDK options class that predates the system_prompt option."""

    def __init__(self, *, model, permission_mode, mcp_servers, allowed_tools):
        self.model = model


async def _run_turn(options_cls):
    """Run one turn against fakes; return (options, prompt_text) as the SDK runner got them."""
    seen = {}

    async def run(*, options, prompt_text, **_):
        seen["options"], seen["prompt_text"] = options, prompt_text
        return SDKRunResult(
            final_text="",
            trace_id=None,
            llm_call_count=0,
            usage=None,
            total_cost_usd=None,
        )

    prompt = SimpleNamespace(text=CORE, prompt_id="core", version="1")
    prompt_service = MagicMock()
    prompt_service.get_core_prompt.return_value = prompt
    orchestrator = TurnOrchestrator(
        model="m",
        mcp_server_name="sefaria",
        prompt_service=prompt_service,
        create_mcp_server=MagicMock(return_value={}),
        tool_runtime=MagicMock(build_sdk_tools=MagicMock(return_value=[])),
        options_builder=SDKOptionsBuilder(
            options_cls=options_cls,
            model="m",
            max_tokens=1000,
            temperature=0.0,
            braintrust_api_key="",
            braintrust_project="",
            braintrust_logging_enabled=False,
            mcp_server_name="sefaria",
        ),
        sdk_runner=MagicMock(run=run),
        guardrail_gate=MagicMock(run_guardrail=AsyncMock(return_value=None)),
        router=MagicMock(
            run_router=AsyncMock(side_effect=lambda span, text, messages: (None, "r", messages))
        ),
        trace_logger=MagicMock(),
    )
    messages = [ConversationMessage(role="user", content="what is Genesis 1:1?")]
    context = MessageContext(summary_text="earlier talk")
    await orchestrator.run_turn(
        messages=messages, core_prompt_id="core", on_progress=None, context=context
    )
    return (
        seen["options"],
        seen["prompt_text"],
        build_turn_prompt(messages=messages, core_prompt=CORE, context=context),
    )


@pytest.mark.asyncio
async def test_system_prompt_in_options_is_core_text_and_prompt_text_is_the_user_prompt():
    options, prompt_text, built = await _run_turn(ClaudeAgentOptions)
    assert options.system_prompt == CORE
    assert prompt_text == built.user_prompt
    assert CORE not in prompt_text


@pytest.mark.asyncio
async def test_without_system_prompt_option_the_full_prompt_is_the_prompt_text():
    _, prompt_text, built = await _run_turn(_OptionsWithoutSystemPrompt)
    assert prompt_text == built.full_prompt
    assert prompt_text.startswith(CORE)
