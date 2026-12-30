"""Questions asked in the widget's voice mode get short, link-first answers."""

from chat.V2.agent.contracts import MessageContext
from chat.V2.agent.prompt_pipeline import build_turn_prompt
from chat.V2.prompts.prompt_fragments import VOICE_MODE_SECTION


def prompt_for(source):
    return build_turn_prompt(
        messages=[], core_prompt="CORE PROMPT", context=MessageContext(source=source)
    ).full_prompt


def test_a_voice_question_gets_the_voice_mode_rules_after_the_core_prompt():
    prompt = prompt_for("voice")
    assert VOICE_MODE_SECTION in prompt
    assert prompt.index("CORE PROMPT") < prompt.index(VOICE_MODE_SECTION)


def test_other_questions_do_not():
    for source in (None, "", "search_no_results"):
        assert VOICE_MODE_SECTION not in prompt_for(source)
