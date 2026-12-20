"""Prompt assembly helpers for Claude agent turns."""

from __future__ import annotations

from dataclasses import dataclass

from ..personalization.signals import message_script
from ..prompts.prompt_fragments import build_prompt
from .contracts import ConversationMessage, MessageContext


@dataclass
class PromptBuildResult:
    conversation_text: str
    full_prompt: str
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
    """Build full prompt text (core prompt + summary/context + conversation)."""
    conversation_text = format_conversation(messages)
    latest = next((m.content for m in reversed(messages) if m.role == "user"), None)
    full_prompt, summary_included = build_prompt(
        conversation_text,
        core_prompt=core_prompt,
        summary_text=context.summary_text,
        page_url=context.page_url,
        instructions_text=context.instructions_text,
        profile_text=context.profile_text,
        ask_profile_used=context.ask_profile_used,
        message_script=message_script(latest) if latest else None,
    )
    return PromptBuildResult(
        conversation_text=conversation_text,
        full_prompt=full_prompt,
        summary_included=summary_included,
    )
