"""
The Claude Agent SDK as a ModelLoop.

The model gets the given tools and nothing else: no built-in tools, no settings files, no
other MCP servers, and an empty folder of its own that is removed with everything the CLI
wrote there. Chat's tracing is never set up here.
"""

import asyncio
import contextlib
import copy
import logging
import os
import tempfile
import uuid
from dataclasses import replace
from pathlib import Path

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    SystemMessage,
    TextBlock,
    ThinkingBlock,
    ToolAnnotations,
    ToolUseBlock,
    create_sdk_mcp_server,
    tool,
)
from claude_agent_sdk.types import StreamEvent
from django.conf import settings

from .base import (
    Limits,
    LoopResult,
    Observer,
    OnUsage,
    Resume,
    ShouldStop,
    Stopped,
    Tool,
    Usage,
    unless_stopped,
)
from .refusal import ApiResult

logger = logging.getLogger("chat.research")

SERVER = "research"
# A whole passage must reach the model: the ledger holds what it was shown.
MAX_RESULT_CHARS = 200_000
INTERRUPT_SECONDS = 2
MAX_OUTPUT_TOKENS = 128_000  # of one turn, thinking included: a long report needs the room
COMPACT_WINDOW = 900_000  # unset, the CLI shortens near 400K; this leaves a full turn within 1M
SUMMARY_TOKENS = 16_000  # written when the CLI shortens a full context, about
_ENDINGS = {"error_max_turns": "max_turns", "error_max_budget_usd": "budget"}


def _sdk_tool(spec: Tool):
    async def handler(args):
        reply = await spec.run(args)
        return {"content": [{"type": "text", "text": reply.text}], "is_error": reply.is_error}

    # The CLI runs calls of one turn at once only for tools marked read-only.
    annotations = ToolAnnotations(readOnlyHint=spec.read_only, maxResultSizeChars=MAX_RESULT_CHARS)
    return tool(spec.name, spec.description, spec.schema, annotations=annotations)(handler)


def _usage(data: dict | None, before: Usage | None = None) -> Usage:
    """An API usage object; a field it leaves out keeps its earlier value."""
    data, before = data or {}, before or Usage()
    return Usage(
        data.get("input_tokens") or before.input_tokens,
        data.get("output_tokens") or before.output_tokens,
        data.get("cache_creation_input_tokens") or before.cache_creation_tokens,
        data.get("cache_read_input_tokens") or before.cache_read_tokens,
    )


def _observe(message: AssistantMessage, observer: Observer) -> None:
    if not message.message_id or message.model == "<synthetic>":
        return
    observer.message_start(message.message_id, message.model, message.usage or {})
    for block in message.content:
        if isinstance(block, TextBlock):
            observer.block(message.message_id, "text", block.text)
        elif isinstance(block, ThinkingBlock):
            observer.block(message.message_id, "thinking", block.thinking)
        elif isinstance(block, ToolUseBlock):
            called = {"id": block.id, "name": block.name, "input": block.input}
            observer.block(message.message_id, "tool", called)


def _log_refusal(category: str) -> None:
    """The category only, never text. Asking for its reasoning is a fault in our own prompt,
    which another model would not mend."""
    level = logging.ERROR if category == "reasoning_extraction" else logging.WARNING
    logger.log(level, "research model refused category=%s", category or "unknown")


def _shortened(message: SystemMessage) -> Usage | None:
    """What it cost, about, when the CLI put a summary in place of a full context. It reports no
    usage for that call, though its own total and its budget include it. The call reads the
    conversation from the prompt cache, so it is priced as that."""
    if message.subtype != "compact_boundary":
        return None
    read = (message.data.get("compact_metadata") or {}).get("pre_tokens")
    return Usage(0, SUMMARY_TOKENS, 0, read if isinstance(read, int) else 0)


class _Open:
    """The message being streamed: its usage so far, and how much it has written."""

    def __init__(self, message_id: str, model: str, usage: Usage):
        self.id, self.model, self.usage, self.chars = message_id, model, usage, 0


class ClaudeSDKLoop:
    def __init__(self, model: str, client_cls: type = ClaudeSDKClient):
        self.model = model
        self.client_cls = client_cls

    def with_model(self, model: str) -> "ClaudeSDKLoop":
        """This loop, led by another model."""
        other = copy.copy(self)
        other.model = model
        return other

    def options(
        self, system: str, tools: list[Tool], limits: Limits, folder: Path
    ) -> ClaudeAgentOptions:
        work, config = folder / "work", folder / "config"
        work.mkdir()
        config.mkdir()
        thinking = {"type": "adaptive"}
        if limits.observer.records:  # the API leaves the text out unless asked
            thinking["display"] = "summarized"
        return ClaudeAgentOptions(
            model=self.model,
            system_prompt=system,
            tools=[],  # no built-in tools
            allowed_tools=[f"mcp__{SERVER}__{t.name}" for t in tools],
            mcp_servers={
                SERVER: create_sdk_mcp_server(SERVER, tools=[_sdk_tool(t) for t in tools])
            },
            strict_mcp_config=True,
            setting_sources=[],
            permission_mode="dontAsk",
            cwd=work,
            max_turns=limits.max_turns,
            max_budget_usd=float(limits.max_cost_usd),
            include_partial_messages=True,
            thinking=thinking,
            effort=limits.effort or settings.DEEP_RESEARCH_EFFORT,
            # The CLI's own messages can quote the research, so they are dropped.
            stderr=lambda line: None,
            env={
                "ANTHROPIC_API_KEY": os.environ.get("ANTHROPIC_API_KEY", ""),
                "BRAINTRUST_API_KEY": "",
                "CLAUDE_CONFIG_DIR": str(config),
                "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                "MAX_MCP_OUTPUT_TOKENS": str(MAX_RESULT_CHARS),
                "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(MAX_OUTPUT_TOKENS),
                "CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(COMPACT_WINDOW),
            },
        )

    async def run(
        self,
        system: str,
        prompt: str,
        tools: list[Tool],
        limits: Limits,
        should_stop: ShouldStop,
        on_usage: OnUsage,
        resume: Resume | None = None,
    ) -> LoopResult:
        result = ApiResult("", "error")
        category = ""  # of a refusal, when the stream says it
        streaming: _Open | None = None
        with tempfile.TemporaryDirectory(prefix="research-") as folder:
            options = self.options(system, tools, limits, Path(folder))
            try:
                async with self.client_cls(options=options) as client:
                    while prompt:
                        async for message in self._messages(client, prompt, should_stop):
                            if isinstance(message, StreamEvent):
                                details = message.event.get("delta", {}).get("stop_details")
                                category = (details or {}).get("category") or category
                                streaming = await self._stream(
                                    message.event, streaming, on_usage, limits.observer
                                )
                            elif isinstance(message, AssistantMessage):
                                _observe(message, limits.observer)
                                if message.message_id and message.usage:
                                    await on_usage(
                                        message.message_id, message.model, _usage(message.usage)
                                    )
                                result.text = "".join(
                                    b.text for b in message.content if isinstance(b, TextBlock)
                                )
                            elif isinstance(message, SystemMessage):
                                if shortened := _shortened(message):
                                    summary = f"summary-{uuid.uuid4().hex}"
                                    await on_usage(summary, self.model, shortened)
                                    limits.observer.compacted(
                                        message.data.get("compact_metadata") or {}, shortened
                                    )
                            elif isinstance(message, ResultMessage):
                                result.usage = _usage(message.usage)
                                # The session's total may be cumulative: never added up
                                if (cost := message.total_cost_usd) is not None:
                                    result.cost_usd = max(result.cost_usd or 0, cost)
                                result.api_status = message.api_error_status
                                result.ended = _ENDINGS.get(
                                    message.subtype, "error" if message.is_error else "end_turn"
                                )
                                if message.stop_reason == "refusal":
                                    result.ended = "refused"
                        # A turn that ends without a tool call ends the CLI's loop
                        go_on = result.ended == "end_turn" and resume and not should_stop()
                        if prompt := resume.on_end() if go_on else None:
                            result.ended = "error"  # until the next result says
            except Stopped:
                result.ended = "stopped"
            except Exception as exc:
                if (getattr(exc, "data", None) or {}).get("stop_reason") == "refusal":
                    result.ended = "refused"
                # The CLI may end on an error after its result: the status says which.
                status = getattr(exc, "api_error_status", None) or result.api_status
                if result.ended != "refused":
                    if status is None:
                        raise
                    result.api_status, result.ended = status, "error"
            finally:
                if result.ended == "refused":
                    _log_refusal(category)
                    limits.observer.refused(category)
                    if category == "reasoning_extraction":
                        result.ended = "error"  # no other model is tried
                if streaming:
                    # Cut off mid-message: the API still bills what was written.
                    written = max(streaming.usage.output_tokens, streaming.chars // 2)
                    usage = replace(streaming.usage, output_tokens=written)
                    cut = {"output_tokens": written}
                    limits.observer.message_end(streaming.id, cut, estimated=True)
                    await on_usage(streaming.id, streaming.model, usage)
        return result

    async def _messages(self, client, prompt: str, should_stop: ShouldStop):
        try:
            await unless_stopped(client.query(prompt), should_stop)
            messages = client.receive_response().__aiter__()
            while True:
                try:
                    yield await unless_stopped(anext(messages), should_stop)
                except StopAsyncIteration:
                    return
        except Stopped:
            # Ask the CLI to stop first, or closing it waits for the turn to end.
            with contextlib.suppress(Exception):
                await asyncio.wait_for(client.interrupt(), INTERRUPT_SECONDS)
            raise

    async def _stream(
        self, event: dict, streaming: _Open | None, on_usage: OnUsage, observer: Observer
    ):
        kind = event.get("type")
        if kind == "message_start":
            message = event.get("message", {})
            streaming = _Open(message.get("id"), message.get("model"), _usage(message.get("usage")))
            observer.message_start(streaming.id, streaming.model, message.get("usage") or {})
            await on_usage(streaming.id, streaming.model, streaming.usage)
        elif kind == "message_stop":
            observer.message_stop()
            return None
        elif not streaming:
            return None
        elif kind == "content_block_delta":
            delta = event.get("delta", {})
            parts = ("text", "thinking", "partial_json")
            streaming.chars += sum(len(delta.get(part) or "") for part in parts)
        elif kind == "message_delta":
            streaming.usage = _usage(event.get("usage"), streaming.usage)
            stop_reason = event.get("delta", {}).get("stop_reason")
            observer.message_end(streaming.id, event.get("usage"), stop_reason)
            await on_usage(streaming.id, streaming.model, streaming.usage)
            return None
        return streaming
