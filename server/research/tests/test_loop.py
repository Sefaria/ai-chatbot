"""The model loops: what the model is allowed, what it costs, and how it is stopped."""

import asyncio
import signal
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, SystemMessage, TextBlock
from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport
from claude_agent_sdk.types import StreamEvent
from django.core.exceptions import ImproperlyConfigured
from django.core.management import CommandError, call_command
from django.utils import timezone

from chat.V2.pricing import compute_cost
from research.agent import ResearchAgent
from research.budget import Budget
from research.loop import claude_sdk, make_loop
from research.loop.base import Limits, Tool, ToolReply, Usage
from research.loop.claude_sdk import ClaudeSDKLoop
from research.loop.scripted import ScriptedLoop
from research.models import ResearchRun
from research.tests.helpers import make_run

MODEL = "claude-sonnet-4-6"
LIMITS = Limits(12, Decimal("1.5"))
TOOLS = ["find", "browse", "read", "links", "resolve", "topic", "dictionary"]
TOOLS += ["note", "review", "submit_report", "correct_report"]


def research_tools():
    run = ResearchRun(limit_tool_calls=40, limit_cost_usd=Decimal("2"), limit_seconds=480)
    return ResearchAgent(run, None, None, Budget(run)).tools()


def test_the_model_thinks_at_the_effort_that_is_set(tmp_path, settings):
    settings.DEEP_RESEARCH_EFFORT = "high"

    options = ClaudeSDKLoop(MODEL).options("System.", research_tools(), LIMITS, tmp_path)

    assert (options.thinking, options.effort) == ({"type": "adaptive"}, "high")


def test_the_default_research_model_has_a_price_and_is_not_the_chat_model():
    from chatbot_server import model_defaults

    assert model_defaults.RESEARCH_MODEL == "claude-opus-5-6"
    assert model_defaults.RESEARCH_MODEL_CHOICES == ("claude-opus-5-6", "claude-sonnet-5-6")
    assert compute_cost(model_defaults.RESEARCH_MODEL, 1_000_000, 1_000_000) == pytest.approx(24)
    fallback = model_defaults.RESEARCH_FALLBACK_MODEL
    assert compute_cost(fallback, 1_000_000, 1_000_000) == pytest.approx(12)


@pytest.mark.parametrize("effort", ["", "extreme"])
def test_the_command_refuses_an_unknown_effort(settings, effort):
    settings.DEEP_RESEARCH_EFFORT = effort

    with pytest.raises(CommandError, match="DEEP_RESEARCH_EFFORT"):
        call_command("run_research_worker")


def test_the_model_is_given_the_research_tools_and_nothing_else(tmp_path):
    with patch.object(
        claude_sdk, "create_sdk_mcp_server", wraps=claude_sdk.create_sdk_mcp_server
    ) as server:
        options = ClaudeSDKLoop(MODEL).options("System.", research_tools(), LIMITS, tmp_path)

    assert [tool.name for tool in server.call_args.kwargs["tools"]] == TOOLS
    assert options.tools == []
    assert options.allowed_tools == [f"mcp__research__{name}" for name in TOOLS]
    assert list(options.mcp_servers) == ["research"]
    assert options.strict_mcp_config is True
    assert options.setting_sources == []
    assert options.permission_mode == "dontAsk"
    assert (options.settings, options.agents, options.skills, options.hooks) == (None,) * 4
    assert (options.plugins, options.add_dirs, options.extra_args) == ([], [], {})
    assert options.can_use_tool is None and options.resume is None
    assert options.continue_conversation is False
    assert options.cwd == tmp_path / "work" and list(options.cwd.iterdir()) == []
    assert options.env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "config")
    assert (options.max_turns, options.max_budget_usd) == (12, 1.5)

    command = SubprocessCLITransport(prompt="", options=options)
    command._cli_path = "claude"
    flags = command._build_command()
    assert "--tools=" in flags and "--strict-mcp-config" in flags
    assert "--setting-sources=" in flags


class FakeClient:
    """Plays SDK messages; `hang` leaves the stream open after them."""

    def __init__(self, messages, hang=False):
        self.messages, self.hang = messages, hang

    def __call__(self, options):
        self.options = options
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def query(self, prompt):
        self.prompt = prompt

    async def interrupt(self):
        self.interrupted = True

    async def receive_response(self):
        for message in self.messages:
            yield message
        if self.hang:
            await asyncio.sleep(60)


def event(kind, **data):
    return StreamEvent(uuid="u", session_id="s", event={"type": kind, **data})


START = event(
    "message_start",
    message={"id": "m1", "model": MODEL, "usage": {"input_tokens": 1000, "output_tokens": 1}},
)
DELTA = event("content_block_delta", delta={"type": "text_delta", "text": "x" * 400})
END = event("message_delta", usage={"output_tokens": 300, "cache_read_input_tokens": 50})


def run_loop(client, should_stop=lambda: False):
    seen = []

    async def on_usage(message_id, model, usage):
        seen.append((message_id, model, usage))

    async def go():
        tool = Tool(
            "read", "Read.", {"type": "object", "properties": {}}, lambda data: ToolReply("")
        )
        loop = ClaudeSDKLoop(MODEL, client_cls=client)
        return await loop.run("System.", "Task.", [tool], LIMITS, should_stop, on_usage)

    return asyncio.run(go()), seen


def test_usage_is_reported_as_each_message_is_streamed():
    usage = {"input_tokens": 1000, "output_tokens": 300}
    client = FakeClient(
        [
            START,
            DELTA,
            AssistantMessage(
                content=[TextBlock("Done")], model=MODEL, message_id="m1", usage=usage
            ),
            END,
            ResultMessage("success", 1, 1, False, 1, "s", total_cost_usd=0.01, usage=usage),
        ]
    )

    result, seen = run_loop(client)

    assert (result.ended, result.text, result.cost_usd) == ("end_turn", "Done", 0.01)
    assert result.usage == Usage(1000, 300)
    assert client.prompt == "Task."
    assert seen[0] == ("m1", MODEL, Usage(1000, 1))
    assert seen[-1] == ("m1", MODEL, Usage(1000, 300, 0, 50))


def test_the_summary_of_a_full_context_is_charged():
    full = SystemMessage(
        subtype="compact_boundary",
        data={"compact_metadata": {"trigger": "auto", "pre_tokens": 250_000}},
    )
    odd = SystemMessage(subtype="compact_boundary", data={})
    other = SystemMessage(subtype="init", data={})
    _, seen = run_loop(FakeClient([other, full, odd]))
    _, again = run_loop(FakeClient([full]))

    # The summary's request reads the same conversation, from the prompt cache
    assert [u for _, _, u in seen] == [Usage(0, 16_000, 0, 250_000), Usage(0, 16_000)]
    # One budget may serve two loops (a fallback): no id comes twice
    assert len({i for i, _, _ in seen + again}) == 3


def test_a_whole_passage_reaches_the_model():
    """Without this hint the CLI writes a long result to a file and shows 2 KB of it."""
    tool = Tool("read", "Read.", {"type": "object", "properties": {}}, None)

    with patch.object(claude_sdk, "tool", wraps=claude_sdk.tool) as make:
        claude_sdk._sdk_tool(tool)

    assert make.call_args.kwargs["annotations"].maxResultSizeChars == 200_000


THINKING = event("content_block_delta", delta={"type": "thinking_delta", "thinking": "x" * 400})


@pytest.mark.parametrize("written", [DELTA, THINKING])
def test_a_stop_in_mid_message_still_charges_what_was_written(written):
    asked = []

    def should_stop():
        asked.append(1)
        return len(asked) > 5

    client = FakeClient([START, written], hang=True)
    result, seen = run_loop(client, should_stop)

    assert result.ended == "stopped" and client.interrupted
    assert seen[-1] == ("m1", MODEL, Usage(1000, 200))


@pytest.mark.parametrize(
    "subtype,ended",
    [("error_max_turns", "max_turns"), ("error_max_budget_usd", "budget"), ("other", "error")],
)
def test_why_a_loop_ended(subtype, ended):
    result, _ = run_loop(FakeClient([ResultMessage(subtype, 1, 1, True, 1, "s")]))

    assert result.ended == ended


def test_the_scripted_loop_is_for_debug_only(settings, tmp_path):
    script = tmp_path / "script.json"
    script.write_text('{"plan": [], "research": []}', encoding="utf-8")
    settings.RESEARCH_LOOP, settings.RESEARCH_SCRIPT = "scripted", str(script)

    settings.DEBUG = False
    with pytest.raises(ImproperlyConfigured):
        make_loop()
    with pytest.raises(ImproperlyConfigured):
        call_command("run_research_worker")

    settings.DEBUG = True
    assert isinstance(make_loop(), ScriptedLoop)


def test_the_loop_setting(settings):
    settings.RESEARCH_LOOP = "claude"
    assert isinstance(make_loop(), ClaudeSDKLoop)

    settings.RESEARCH_LOOP = "other"
    with pytest.raises(ImproperlyConfigured):
        make_loop()


def test_the_command_refuses_a_model_without_a_price(settings):
    settings.RESEARCH_LOOP, settings.DEEP_RESEARCH_MODEL = "claude", "a-model-with-no-price"

    with pytest.raises(CommandError):
        call_command("run_research_worker")


@pytest.mark.django_db
def test_the_provider_total_is_charged_when_it_is_higher():
    from asgiref.sync import async_to_sync

    run = make_run()
    budget = Budget(run)
    async_to_sync(budget.on_usage)("m", MODEL, Usage(1000, 100))
    async_to_sync(budget.on_usage)("m", MODEL, Usage(1000, 100))  # the same message again
    assert budget.spent == Decimal("0.0045")

    async_to_sync(budget.reconcile)(0.01)
    async_to_sync(budget.on_usage)("none", "<synthetic>", Usage())

    assert ResearchRun.objects.get(pk=run.pk).cost_usd == Decimal("0.01")


def test_the_command_starts_a_worker_that_stops_on_sigterm(settings):
    settings.RESEARCH_LOOP, settings.DEEP_RESEARCH_MODEL = "claude", MODEL
    settings.DEEP_RESEARCH_MODEL_CHOICES = []
    handlers = {}

    with (
        patch("signal.signal", handlers.__setitem__),
        patch("research.worker.Worker.run_forever", autospec=True) as forever,
    ):
        call_command("run_research_worker")

    worker = forever.call_args.args[0]
    handlers[signal.SIGTERM](signal.SIGTERM, None)
    assert worker.shutting_down


@pytest.mark.django_db
@pytest.mark.parametrize("left,refused", [(890, "time_limit"), (920, None)])
def test_the_default_reserve_leaves_time_for_one_real_report(left, refused):
    """A long report and its repair take minutes: a real short one took 93 seconds."""
    started = timezone.now() - timedelta(seconds=5400 - left)
    run = make_run(started_at=started, limit_seconds=5400)

    assert Budget(run).refusal() == refused
