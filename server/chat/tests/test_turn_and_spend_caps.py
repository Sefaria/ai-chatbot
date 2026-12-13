"""Turn and spend caps, output-token cap, timeout, duplicate tool calls, tighter repair."""

import asyncio
import time as real_time
from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from claude_agent_sdk import ClaudeAgentOptions
from claude_agent_sdk.types import TextBlock, ToolUseBlock
from django.conf import settings

from chat.V2.agent import sdk_runner as sdk_runner_module
from chat.V2.agent.sdk_options_builder import SDKOptionsBuilder
from chat.V2.agent.sdk_runner import ClaudeSDKRunner
from chat.V2.agent.turn_orchestrator import repair_options


def _build(**overrides):
    builder = SDKOptionsBuilder(
        options_cls=ClaudeAgentOptions,
        model="claude-test",
        max_tokens=4321,
        braintrust_api_key="",
        braintrust_project="",
        braintrust_logging_enabled=False,
        mcp_server_name="sefaria",
        **overrides,
    )
    options, _ = builder.build(system_prompt="t", mcp_server={}, allowed_tools=[])
    return options


def test_output_token_cap_goes_to_the_cli_environment():
    assert _build().env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "4321"


def test_turn_and_budget_caps_reach_the_options():
    options = _build(max_turns=7, max_budget_usd=0.5)
    assert (options.max_turns, options.max_budget_usd) == (7, 0.5)


def test_defaults_set_no_caps_on_the_builder():
    options = _build()
    assert (options.max_turns, options.max_budget_usd) == (None, None)


def test_settings_defaults():
    assert settings.AGENT_MAX_TURNS == 25


def test_repair_pass_is_tighter_and_uses_the_remaining_budget():
    options = _build(max_turns=25, max_budget_usd=1.0)
    repair = repair_options(options, spent_usd=0.4)
    assert repair.max_turns == settings.AGENT_REPAIR_MAX_TURNS < 25
    assert repair.max_budget_usd == pytest.approx(0.6)
    assert options.max_turns == 25  # the original is untouched


def test_repair_budget_never_goes_negative():
    assert repair_options(_build(max_budget_usd=1.0), spent_usd=3.0).max_budget_usd == 0.0


@dataclass
class Result:
    subtype: str
    usage: dict
    total_cost_usd: float


@dataclass
class Assistant:
    content: list
    usage: dict | None = None
    message_id: str | None = None


def _client(messages, delay=0.0):
    class Client:
        def __init__(self, *, options):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def query(self, prompt):
            pass

        async def receive_response(self):
            for message in messages:
                if delay:
                    await asyncio.sleep(delay)
                yield message

    return Client


def _runner(messages, **kwargs):
    return ClaudeSDKRunner(
        client_cls=_client(messages, kwargs.pop("delay", 0.0)),
        assistant_message_cls=Assistant,
        result_message_cls=Result,
        **kwargs,
    )


async def _run(runner):
    return await runner.run(options=None, prompt_text="q")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("subtype", "reason"),
    [
        ("success", None),
        ("error_max_turns", "max_turns"),
        ("error_max_budget_usd", "max_budget"),
    ],
)
async def test_result_subtype_is_reported(subtype, reason):
    result = await _run(_runner([Result(subtype, {}, 0.1)]))
    assert result.stop_reason == reason


@pytest.mark.asyncio
async def test_wall_clock_timeout_stops_the_run():
    runner = _runner([Assistant([]), Result("success", {}, 0.1)], delay=0.5, timeout_s=0.1)
    assert (await _run(runner)).stop_reason == "timeout"


def _call(path="Genesis 1:1"):
    return Assistant([ToolUseBlock(id="1", name="get_text", input={"ref": path})])


@pytest.mark.asyncio
async def test_repeated_identical_tool_call_stops_the_run():
    messages = [_call()] * 4 + [Result("success", {}, 0.1)]
    result = await _run(_runner(messages, duplicate_tool_call_limit=3))
    assert result.stop_reason == "duplicate_tool_call"


@pytest.mark.asyncio
async def test_different_tool_inputs_are_not_duplicates():
    messages = [_call(f"Genesis 1:{i}") for i in range(1, 6)] + [Result("success", {}, 0.1)]
    result = await _run(_runner(messages, duplicate_tool_call_limit=3))
    assert result.stop_reason is None


@pytest.mark.asyncio
@pytest.mark.parametrize("subtype", ["error_max_turns", "error_max_budget_usd"])
async def test_cap_stop_does_not_return_partial_text(subtype):
    messages = [Assistant([TextBlock("Let me look that up")]), Result(subtype, {}, 0.1)]
    assert (await _run(_runner(messages))).final_text == ""


@pytest.mark.asyncio
async def test_timeout_does_not_return_partial_text():
    messages = [Assistant([TextBlock("Let me look that up")]), Result("success", {}, 0.1)]
    result = await _run(_runner(messages, delay=0.3, timeout_s=0.45))
    assert result.stop_reason == "timeout"
    assert result.final_text == ""


@pytest.mark.asyncio
async def test_duplicate_tool_call_stop_does_not_return_partial_text():
    messages = [Assistant([TextBlock("Let me look that up")])] + [_call()] * 4
    result = await _run(_runner(messages, duplicate_tool_call_limit=3))
    assert result.stop_reason == "duplicate_tool_call"
    assert result.final_text == ""


@pytest.mark.asyncio
async def test_normal_run_still_returns_its_text():
    messages = [Assistant([TextBlock("Genesis opens with creation.")]), Result("success", {}, 0.1)]
    assert (await _run(_runner(messages))).final_text == "Genesis opens with creation."


def _ticking_clock(monkeypatch):
    """A monotonic clock that advances 1s per reading (the real asyncio clock is untouched)."""
    ticks = iter(range(1000))
    monkeypatch.setattr(
        sdk_runner_module,
        "time",
        SimpleNamespace(monotonic=lambda: float(next(ticks)), time=real_time.time),
    )


@pytest.mark.asyncio
async def test_deadline_is_checked_on_every_message_not_only_while_waiting(monkeypatch):
    # Messages that arrive back to back never leave a pending read, so only a per-message
    # check can stop a model that keeps streaming.
    _ticking_clock(monkeypatch)
    messages = [Assistant([TextBlock("x")]) for _ in range(50)] + [Result("success", {}, 0.1)]
    result = await _run(_runner(messages, timeout_s=5.0))
    assert result.stop_reason == "timeout"
    assert result.llm_call_count < 10


@pytest.mark.asyncio
async def test_timeout_keeps_assistant_usage_and_logs_that_cost_is_partial(monkeypatch):
    warnings = []
    monkeypatch.setattr(
        sdk_runner_module.logger, "warning", lambda msg, *args: warnings.append(msg % args)
    )
    usage = {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100}
    _ticking_clock(monkeypatch)
    messages = [
        Assistant([TextBlock("a")], usage=usage, message_id="m1"),
        Assistant([TextBlock("b")], usage=usage, message_id="m1"),  # same API message
        Assistant([TextBlock("c")], usage={"input_tokens": 1}, message_id="m2"),
        Assistant([TextBlock("d")], usage={"input_tokens": 1000}, message_id="m3"),  # too late
        Result("success", {}, 0.1),
    ]
    result = await _run(_runner(messages, timeout_s=3.5))
    assert result.stop_reason == "timeout"
    assert result.total_cost_usd is None
    assert result.usage == {"input_tokens": 11, "output_tokens": 5, "cache_read_input_tokens": 100}
    assert any("cost is unknown" in w for w in warnings)


@pytest.mark.asyncio
async def test_sdk_reported_cost_is_kept_when_the_run_stops_after_its_result():
    messages = [Assistant([TextBlock("x")]), Result("error_max_turns", {"input_tokens": 7}, 0.42)]
    result = await _run(_runner(messages))
    assert (result.total_cost_usd, result.usage) == (0.42, {"input_tokens": 7})


@pytest.mark.asyncio
async def test_substantial_answer_survives_an_early_stop():
    answer = "Genesis opens with creation. " * 20
    assert len(answer.strip()) >= 400
    messages = [Assistant([TextBlock(answer)]), Result("error_max_turns", {}, 0.1)]
    assert (await _run(_runner(messages))).final_text == answer


@pytest.mark.asyncio
async def test_short_text_is_blanked_on_an_early_stop_so_the_fallback_runs():
    messages = [Assistant([TextBlock("x" * 399)]), Result("error_max_turns", {}, 0.1)]
    assert (await _run(_runner(messages))).final_text == ""


@pytest.mark.asyncio
async def test_only_text_after_the_last_tool_call_counts_toward_the_threshold():
    long_narration = "Let me look that up. " * 30
    messages = [
        Assistant([TextBlock(long_narration), ToolUseBlock(id="1", name="t", input={})]),
        Assistant([TextBlock("short")]),
        Result("error_max_turns", {}, 0.1),
    ]
    assert (await _run(_runner(messages))).final_text == ""
