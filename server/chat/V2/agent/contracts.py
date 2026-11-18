"""Shared contracts for the V2 Claude agent runtime."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol


class TurnCancelled(Exception):
    """Raised inside the agent when the user abandons the turn.

    Unwinding out of the SDK's `async with` block is what makes the cancel real:
    it closes the ClaudeSDKClient, which terminates the agent subprocess, so no
    further model calls are billed.
    """


#: Polled by the agent between steps. True means "stop now".
CancelCheck = Callable[[], bool]


@dataclass
class AgentProgressUpdate:
    """Streamed to the client via SSE during a single chat turn."""

    type: str  # 'status', 'tool_start', 'tool_end', 'complete', 'appetizer', 'content_delta', 'content_done'
    text: str | None = None
    tool_name: str | None = None
    tool_input: dict | None = None
    description: str | None = None  # human-readable tool call label
    is_error: bool | None = None
    output_preview: str | None = None
    appetizer_data: dict | None = None  # {topicSlug, topicTitle, topicUrl}
    ref_data: dict | None = None  # {is_ref, url_ref, en, he} for ref-bearing tools


@dataclass
class ConversationMessage:
    """A single turn in the conversation history passed to the agent."""

    role: str  # 'user' or 'assistant'
    content: str


@dataclass
class MessageContext:
    """Per-request context passed through the agent layer for prompting and tracing."""

    summary_text: str | None = None
    page_url: str | None = None
    session_id: str | None = None
    origin: str | None = None
    is_staff: bool = False
    labs: bool = False
    user_id: str | None = None
    sefaria_user_id: str | None = None
    encrypted_user_token: str | None = None
    turn_number: int | None = None
    # The user's Profile and Instructions for the prompt (see chat/V2/personalization).
    profile_text: str | None = None
    instructions_text: str | None = None
    # Root-span metadata from personalization.runtime; None leaves the trace alone.
    personalization_meta: dict[str, Any] | None = None
    # Lab only: the answering prompt asks for the `<profile_used>` line.
    ask_profile_used: bool = False
    sdk_resume_session_id: str | None = None  # SDK session to resume (native multi-turn)


@dataclass
class AgentResponse:
    """Returned by send_message(); consumed by views + logging layers."""

    content: str
    tool_calls: list[dict[str, Any]]
    latency_ms: int
    model: str | None = None
    trace_id: str | None = None
    llm_calls: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_creation_tokens: int | None = None
    cache_read_tokens: int | None = None
    total_cost_usd: float | None = None
    # The guardrail refused the question; `content` is its refusal reply.
    refused: bool = False
    # Narration rounds that preceded `content`, in display order. Shown to the
    # user in history (see ChatMessage.MessageKind) but never re-sent to the
    # model as conversation history or fed to the summarizer.
    narration_segments: list[str] = field(default_factory=list)
    # The turn's root span, exported so the after-turn memory update can log a child span.
    span_export: str | None = None
    # The line the model wrote about what the Profile changed (lab only); never part of `content`.
    profile_used: str | None = None
    sdk_session_id: str | None = None  # SDK session to resume next turn


ProgressCallback = Callable[[AgentProgressUpdate], None]


class ProgressSink(Protocol):
    def emit(self, update: AgentProgressUpdate) -> None: ...


class GuardrailGate(Protocol):
    async def run_guardrail(
        self, bt_span: Any, user_message: str, context: MessageContext, start_time: float
    ) -> AgentResponse | None: ...


class SdkRunner(Protocol):
    async def run(
        self,
        options: Any,
        prompt_text: str,
        on_text_delta: Callable[[str], None] | None = None,
        on_first_final_text_delta: Callable[[], None] | None = None,
        should_cancel: CancelCheck | None = None,
    ) -> Any: ...


class TraceLogger(Protocol):
    def log_input(
        self, bt_span: Any, user_message: str, context: MessageContext, model: str
    ) -> None: ...
