"""Prompt assembly helpers for Claude agent turns."""

from __future__ import annotations

from dataclasses import dataclass

from ..prompts.prompt_fragments import build_prompt
from .contracts import ConversationMessage, MessageContext


@dataclass
class PromptBuildResult:
    conversation_text: str
    system_prompt: str  # static core prompt only: byte-stable across turns for prompt caching
    user_prompt: str  # per-turn summary + page context + conversation
    full_prompt: str  # system_prompt + user_prompt, for SDKs without a system_prompt option
    summary_included: bool


def format_conversation(messages: list[ConversationMessage]) -> str:
    """Serialize conversation history into plain text for SDK prompting."""
    lines: list[str] = []
    for message in messages:
        role = "User" if message.role == "user" else "Assistant"
        lines.append(f"{role}: {message.content}")
    return "\n".join(lines)


def build_turn_prompt(
    *,
    messages: list[ConversationMessage],
    core_prompt: str,
    context: MessageContext,
) -> PromptBuildResult:
    """Build the turn prompt.

    The system prompt is the static core prompt only, so it is identical across turns
    and can be cached. The per-turn summary, page context and conversation go in the
    user prompt.
    """
    if not core_prompt.strip():
        raise ValueError("core_prompt cannot be empty")
    conversation_text = format_conversation(messages)
    user_prompt, summary_included = build_prompt(
        conversation_text,
        summary_text=context.summary_text,
        page_url=context.page_url,
    )
    full_prompt, _ = build_prompt(
        conversation_text,
        core_prompt=core_prompt,
        summary_text=context.summary_text,
        page_url=context.page_url,
    )
    return PromptBuildResult(
        conversation_text=conversation_text,
        system_prompt=core_prompt,
        user_prompt=user_prompt,
        full_prompt=full_prompt,
        summary_included=summary_included,
    )
