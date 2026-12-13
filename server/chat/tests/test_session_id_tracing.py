"""metadata.session_id is the conversation id on every span; the agent run id is separate."""

from unittest.mock import AsyncMock, MagicMock, patch

from chat.V2.agent import tracing_guard
from chat.V2.agent.contracts import MessageContext
from chat.V2.agent.trace_logger import BraintrustTraceLogger


def test_remap_moves_agent_run_id_aside():
    with tracing_guard.conversation_session("conv-1"):
        out = tracing_guard.remap_session_metadata({"session_id": "agent-9", "num_turns": 2})
    assert out == {"session_id": "conv-1", "agent_session_id": "agent-9", "num_turns": 2}


def test_remap_is_noop_without_conversation():
    assert tracing_guard.remap_session_metadata({"session_id": "agent-9"}) == {
        "session_id": "agent-9"
    }


def test_started_span_and_later_logs_carry_conversation_id():
    span = MagicMock()
    logged = span.log
    with patch.object(tracing_guard, "_original_start_span", return_value=span) as start:
        with tracing_guard.conversation_session("conv-1"):
            result = tracing_guard._guarded_start_span(
                name="Claude Agent", metadata={"session_id": "agent-9"}
            )
            result.log(metadata={"session_id": "agent-9", "num_turns": 1})
    assert start.call_args.kwargs["metadata"] == {
        "session_id": "conv-1",
        "agent_session_id": "agent-9",
    }
    assert logged.call_args.kwargs["metadata"] == {
        "session_id": "conv-1",
        "agent_session_id": "agent-9",
        "num_turns": 1,
    }


def test_span_without_metadata_gets_conversation_id():
    with patch.object(tracing_guard, "_original_start_span", return_value=MagicMock()) as start:
        with tracing_guard.conversation_session("conv-1"):
            tracing_guard._guarded_start_span(name="tool")
    assert start.call_args.kwargs["metadata"] == {"session_id": "conv-1"}


def test_root_span_logs_conversation_id_and_agent_session_id():
    span = MagicMock()
    trace_logger = BraintrustTraceLogger()
    trace_logger.log_input(
        bt_span=span, user_message="hi", context=MessageContext(session_id="conv-1"), model="m"
    )
    assert span.log.call_args.kwargs["metadata"]["session_id"] == "conv-1"
    trace_logger.log_agent_session(bt_span=span, agent_session_id="agent-9")
    assert span.log.call_args.kwargs["metadata"] == {"agent_session_id": "agent-9"}


def test_no_agent_session_id_logs_nothing():
    span = MagicMock()
    BraintrustTraceLogger().log_agent_session(bt_span=span, agent_session_id=None)
    span.log.assert_not_called()


def test_remap_without_conversation_id_drops_agent_run_id_from_session_id():
    with tracing_guard.conversation_session(""):
        out = tracing_guard.remap_session_metadata({"session_id": "agent-9", "num_turns": 2})
    assert out == {"agent_session_id": "agent-9", "num_turns": 2}


def test_guarded_span_without_conversation_id_moves_run_id():
    with patch.object(tracing_guard, "_original_start_span", return_value=MagicMock()) as start:
        with tracing_guard.conversation_session(None):
            tracing_guard._guarded_start_span(name="x", metadata={"session_id": "agent-9"})
    assert start.call_args.kwargs["metadata"] == {"agent_session_id": "agent-9"}


def test_install_tracing_guard_patches_sdk_tracing_start_span(monkeypatch):
    import braintrust.integrations.claude_agent_sdk.tracing as sdk_tracing
    import braintrust.logger as bt_logger

    monkeypatch.setattr(tracing_guard, "_installed", False)
    monkeypatch.setattr(sdk_tracing, "_bt_start_span", object())
    monkeypatch.setattr(bt_logger, "start_span", bt_logger.start_span)
    tracing_guard.install_tracing_guard()
    assert sdk_tracing._bt_start_span is tracing_guard._guarded_start_span


def test_runner_result_carries_agent_session_id():
    import asyncio
    from dataclasses import dataclass

    from chat.V2.agent.sdk_runner import ClaudeSDKRunner

    @dataclass
    class Result:
        usage: dict
        total_cost_usd: float
        session_id: str

    class Client:
        trace_id = "t"

        def __init__(self, *, options):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def query(self, prompt_text):
            pass

        async def receive_response(self):
            yield Result(usage={}, total_cost_usd=0.0, session_id="agent-9")

    runner = ClaudeSDKRunner(
        client_cls=Client, assistant_message_cls=type("A", (), {}), result_message_cls=Result
    )
    result = asyncio.run(runner.run(options=object(), prompt_text="p"))
    assert result.agent_session_id == "agent-9"


def test_service_runs_turn_inside_conversation_context():
    import asyncio

    from chat.V2.agent import claude_service

    seen = {}

    async def run_turn(**kwargs):
        seen["session"] = tracing_guard._conversation_session_id.get()
        return "response"

    service = object.__new__(claude_service.ClaudeAgentService)
    service.braintrust_logging_enabled = False
    service._orchestrator = MagicMock(run_turn=run_turn)
    out = asyncio.run(service.send_message([], context=MessageContext(session_id="conv-1")))
    assert out == "response"
    assert seen["session"] == "conv-1"
    assert tracing_guard._conversation_session_id.get() is None


def test_orchestrator_logs_agent_session_on_root_span():
    import asyncio

    from chat.V2.agent import turn_orchestrator
    from chat.V2.agent.contracts import ConversationMessage
    from chat.V2.agent.sdk_runner import SDKRunResult

    span = MagicMock()
    sdk_result = SDKRunResult(
        final_text="ok",
        trace_id="t",
        llm_call_count=1,
        usage=None,
        total_cost_usd=None,
        agent_session_id="agent-9",
    )
    sdk_runner = MagicMock(run=AsyncMock(return_value=sdk_result))
    guardrail = MagicMock(run_guardrail=AsyncMock(return_value=None))
    router = MagicMock(run_router=AsyncMock(return_value=(None, "r", [])))
    options_builder = MagicMock(build=MagicMock(return_value=(object(), True)))
    orchestrator = turn_orchestrator.TurnOrchestrator(
        model="m",
        mcp_server_name="s",
        prompt_service=MagicMock(),
        create_mcp_server=MagicMock(),
        tool_runtime=MagicMock(),
        options_builder=options_builder,
        sdk_runner=sdk_runner,
        guardrail_gate=guardrail,
        router=router,
        trace_logger=BraintrustTraceLogger(),
    )
    validation = MagicMock(is_valid=True, issues=[])
    with (
        patch.object(turn_orchestrator, "current_span", return_value=span),
        patch.object(turn_orchestrator, "build_turn_prompt", return_value=MagicMock()),
        patch.object(turn_orchestrator, "get_tools_for_labs", return_value=[]),
        patch.object(turn_orchestrator, "ResponseLinkValidator"),
        patch.object(
            turn_orchestrator.TurnOrchestrator,
            "_validate_links",
            new=AsyncMock(return_value=validation),
        ),
    ):
        asyncio.run(
            orchestrator.run_turn(
                messages=[ConversationMessage(role="user", content="hi")],
                core_prompt_id=None,
                on_progress=None,
                context=MessageContext(session_id="conv-1"),
            )
        )
    logged = [c.kwargs.get("metadata") for c in span.log.call_args_list]
    assert {"agent_session_id": "agent-9"} in logged
