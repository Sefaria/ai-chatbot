"""Prompt assembly helpers for Claude agent turns."""

from __future__ import annotations

from dataclasses import dataclass

from ..prompts.prompt_fragments import SECTION_SEPARATOR, build_prompt, personalization_parts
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
    full_prompt, summary_included = build_prompt(
        conversation_text,
        core_prompt=core_prompt,
        summary_text=context.summary_text,
        page_url=context.page_url,
        instructions_text=context.instructions_text,
        profile_text=context.profile_text,
        ask_profile_used=context.ask_profile_used,
    )
    return PromptBuildResult(
        conversation_text=conversation_text,
        full_prompt=full_prompt,
        summary_included=summary_included,
    )


PROFILE_PLACEMENTS = ("system", "user_turn")


def build_native_turn_prompt(
    *,
    messages: list[ConversationMessage],
    core_prompt: str,
    context: MessageContext,
    include_summary: bool,
    profile_placement: str = "system",
) -> PromptBuildResult:
    """Build a turn for a resumable SDK session (native multi-turn).

    History comes from the stored transcript. Per-turn context (page, and the summary when
    starting a fresh session) rides on the user message. Personalization (chapter, Instructions,
    Profile) goes where `profile_placement` says (spike-only switch):

    - "system": appended to the core prompt. The system prompt is not snapshotted, so the
      newest Profile applies every turn; it is cache-stable until the Profile changes.
    - "user_turn": the system prompt is the core prompt alone (stable across users and turns),
      and the blocks lead this turn's user message, so they also stay in the transcript.
    """
    if profile_placement not in PROFILE_PLACEMENTS:
        raise ValueError(f"unknown profile placement: {profile_placement!r}")
    last_user_message = next(
        (message.content for message in reversed(messages) if message.role == "user"), ""
    )
    personal = {
        "instructions_text": context.instructions_text,
        "profile_text": context.profile_text,
        "ask_profile_used": context.ask_profile_used,
    }
    in_user_turn = profile_placement == "user_turn"
    turn_text, summary_included = build_prompt(
        last_user_message,
        summary_text=context.summary_text if include_summary else None,
        page_url=context.page_url,
        **(personal if in_user_turn else {}),
    )
    system_prompt = (
        core_prompt
        if in_user_turn
        else SECTION_SEPARATOR.join([core_prompt, *personalization_parts(**personal)])
    )
    return PromptBuildResult(
        conversation_text=turn_text,
        full_prompt=system_prompt,
        summary_included=summary_included,
    )
