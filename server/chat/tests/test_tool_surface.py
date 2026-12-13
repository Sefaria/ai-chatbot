"""The agent's options lock the tool surface, and the startup check enforces it."""

import logging

import pytest
from claude_agent_sdk import ClaudeAgentOptions
from claude_agent_sdk.types import SystemMessage

from chat.V2.agent import tool_surface
from chat.V2.agent.sdk_options_builder import SDKOptionsBuilder
from chat.V2.agent.sdk_runner import ClaudeSDKRunner
from chat.V2.agent.tool_surface import ToolSurfaceError, check_effective_tools


class _Capture(logging.Handler):
    """chat.agent does not propagate, so caplog never sees it; attach a handler directly."""

    def __init__(self):
        super().__init__()
        self.text = ""

    def emit(self, record):
        self.text += record.getMessage() + "\n"


@pytest.fixture
def caplog():
    handler = _Capture()
    logger = logging.getLogger("chat.agent")
    logger.addHandler(handler)
    yield handler
    logger.removeHandler(handler)


SEFARIA_TOOLS = ["mcp__sefaria__get_text", "mcp__sefaria__search"]


def _options():
    builder = SDKOptionsBuilder(
        options_cls=ClaudeAgentOptions,
        model="claude-test",
        max_tokens=1000,
        temperature=0.0,
        braintrust_api_key="",
        braintrust_project="",
        braintrust_logging_enabled=False,
        mcp_server_name="sefaria",
    )
    options, _ = builder.build(system_prompt="t", mcp_server={}, allowed_tools=SEFARIA_TOOLS)
    return options


def test_options_lock_the_surface():
    options = _options()
    assert options.permission_mode == "dontAsk"
    assert options.setting_sources == []
    assert options.strict_mcp_config is True
    assert options.tools == []
    assert list(options.mcp_servers) == ["sefaria"]


def test_check_passes_and_logs_exactly_the_sefaria_tools(monkeypatch):
    logged = []
    monkeypatch.setattr(tool_surface.logger, "info", lambda msg, *args: logged.append(msg % args))
    assert check_effective_tools({"tools": SEFARIA_TOOLS}) is True
    assert logged == [f"Agent effective tools: {sorted(SEFARIA_TOOLS)}"]


@pytest.mark.parametrize("extra", ["Bash", "Read", "ListMcpResourcesTool", "mcp__other__thing"])
def test_check_logs_a_foreign_tool_without_raising_by_default(extra, caplog):
    assert check_effective_tools({"tools": [*SEFARIA_TOOLS, extra]}) is False
    assert extra in caplog.text


@pytest.mark.parametrize("extra", ["Bash", "Read", "WebFetch", "mcp__other__thing"])
def test_check_raises_on_a_foreign_tool_when_enforcing(extra):
    with pytest.raises(ToolSurfaceError, match=extra):
        check_effective_tools({"tools": [*SEFARIA_TOOLS, extra]}, enforce=True)


def test_prefix_follows_the_server_name():
    assert check_effective_tools({"tools": ["mcp__renamed__get_text"]}, "renamed") is True
    assert check_effective_tools({"tools": ["mcp__sefaria__get_text"]}, "renamed") is False


@pytest.mark.parametrize("data", [{}, {"tools": None}, {"tools": "Bash"}])
def test_check_warns_when_the_init_has_no_tools_list(data, caplog):
    assert check_effective_tools(data, enforce=True) is None
    assert "no tools list" in caplog.text


def _client(*messages):
    class _Client:
        def __init__(self, options):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def query(self, prompt):
            pass

        async def receive_response(self):
            for message in messages:
                yield message

    return _Client


FOREIGN_INIT = SystemMessage(subtype="init", data={"tools": ["Bash", *SEFARIA_TOOLS]})


@pytest.mark.asyncio
async def test_runner_aborts_on_a_foreign_tool_only_when_enforcing():
    runner = ClaudeSDKRunner(client_cls=_client(FOREIGN_INIT), tool_surface_enforce=True)
    with pytest.raises(ToolSurfaceError):
        await runner.run(options=None, prompt_text="hi")


@pytest.mark.asyncio
async def test_runner_default_flags_a_foreign_tool_and_finishes_the_turn():
    runner = ClaudeSDKRunner(client_cls=_client(FOREIGN_INIT))
    result = await runner.run(options=None, prompt_text="hi")
    assert result.tool_surface_ok is False


@pytest.mark.asyncio
async def test_runner_warns_when_no_init_message_arrives(caplog):
    runner = ClaudeSDKRunner(client_cls=_client())
    result = await runner.run(options=None, prompt_text="hi")
    assert result.tool_surface_ok is None
    assert "never received an init message" in caplog.text


@pytest.mark.asyncio
async def test_runner_uses_the_configured_server_name():
    init = SystemMessage(subtype="init", data={"tools": ["mcp__renamed__get_text"]})
    runner = ClaudeSDKRunner(client_cls=_client(init), mcp_server_name="renamed")
    assert (await runner.run(options=None, prompt_text="hi")).tool_surface_ok is True


@pytest.mark.parametrize("value", [True, False, None])
def test_trace_logger_logs_the_surface_verdict_every_turn(value):
    from unittest.mock import MagicMock

    from chat.V2.agent.trace_logger import BraintrustTraceLogger

    span = MagicMock()
    BraintrustTraceLogger().log_tool_surface(bt_span=span, tool_surface_ok=value)
    span.log.assert_called_once_with(metadata={"tool_surface_ok": value})


@pytest.mark.asyncio
async def test_runner_reads_the_init_message_through_the_injected_class():
    class FakeSystem:
        subtype = "init"
        data = {"tools": ["Bash", *SEFARIA_TOOLS]}

    runner = ClaudeSDKRunner(client_cls=_client(FakeSystem()), system_message_cls=FakeSystem)
    assert (await runner.run(options=None, prompt_text="hi")).tool_surface_ok is False
