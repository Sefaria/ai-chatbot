"""Spike: Profile/Instructions placement on native multi-turn turns (PERSONALIZATION_PROFILE_PLACEMENT)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from django.test import override_settings

from chat.tests.test_native_multi_turn import _orchestrator, _sdk_result, _valid_links
from chat.V2.agent.contracts import ConversationMessage, MessageContext
from chat.V2.agent.prompt_pipeline import build_native_turn_prompt

PROFILE = "Learns Daf Yomi in Hebrew."
INSTRUCTIONS = "Keep answers short."


def _context(**kwargs):
    return MessageContext(
        summary_text="SUMMARY",
        page_url="https://www.sefaria.org/Genesis.1",
        profile_text=PROFILE,
        instructions_text=INSTRUCTIONS,
        **kwargs,
    )


def _messages():
    return [ConversationMessage(role="user", content="And what about Rashi?")]


def _native(placement, **context_kwargs):
    return build_native_turn_prompt(
        messages=_messages(),
        core_prompt="core",
        context=_context(**context_kwargs),
        include_summary=False,
        profile_placement=placement,
    )


def test_system_placement_puts_profile_after_core_prompt():
    result = _native("system")
    assert result.full_prompt.startswith("core")
    assert PROFILE in result.full_prompt and INSTRUCTIONS in result.full_prompt
    assert PROFILE not in result.conversation_text
    assert result.conversation_text.endswith("And what about Rashi?")


def test_user_turn_placement_keeps_system_prompt_to_core_only():
    result = _native("user_turn")
    assert result.full_prompt == "core"
    assert PROFILE in result.conversation_text and INSTRUCTIONS in result.conversation_text
    assert result.conversation_text.endswith("And what about Rashi?")
    # Personalization precedes page context and the question.
    assert result.conversation_text.index(PROFILE) < result.conversation_text.index("Genesis.1")


def test_without_profile_or_instructions_both_placements_match_pr247():
    for placement in ("system", "user_turn"):
        result = build_native_turn_prompt(
            messages=_messages(),
            core_prompt="core",
            context=MessageContext(page_url="https://www.sefaria.org/Genesis.1"),
            include_summary=False,
            profile_placement=placement,
        )
        assert result.full_prompt == "core"


def test_profile_used_chapter_follows_the_profile():
    system = _native("system", ask_profile_used=True)
    user_turn = _native("user_turn", ask_profile_used=True)
    assert "profile_used" in system.full_prompt
    assert "profile_used" in user_turn.conversation_text
    assert "profile_used" not in user_turn.full_prompt


def test_unknown_placement_is_refused():
    with pytest.raises(ValueError):
        _native("sideways")


def _run(placement, resume_id="sdk-old"):
    sdk_runner = MagicMock(run=AsyncMock(return_value=_sdk_result()))
    with override_settings(PERSONALIZATION_PROFILE_PLACEMENT=placement), _valid_links():
        asyncio.run(
            _orchestrator(sdk_runner, object()).run_turn(
                messages=_messages(),
                core_prompt_id=None,
                on_progress=None,
                context=_context(sdk_resume_session_id=resume_id),
            )
        )
    return sdk_runner.run.call_args.kwargs


@pytest.mark.parametrize("placement", ["system", "user_turn"])
def test_orchestrator_honours_placement_setting(placement):
    call = _run(placement)
    in_system = PROFILE in call["options"]["system_prompt"]
    in_turn = PROFILE in call["prompt_text"]
    assert (in_system, in_turn) == ((True, False) if placement == "system" else (False, True))


def test_resume_fallback_keeps_the_profile():
    sdk_runner = MagicMock(
        run=AsyncMock(side_effect=[RuntimeError("no transcript"), _sdk_result()])
    )
    with _valid_links():
        asyncio.run(
            _orchestrator(sdk_runner, object()).run_turn(
                messages=_messages(),
                core_prompt_id=None,
                on_progress=None,
                context=_context(sdk_resume_session_id="sdk-old"),
            )
        )
    fallback = sdk_runner.run.call_args_list[1].kwargs
    assert PROFILE in fallback["options"]["system_prompt"]
    assert "SUMMARY" in fallback["prompt_text"]
