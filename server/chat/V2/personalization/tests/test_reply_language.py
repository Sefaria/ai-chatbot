"""The reply language follows the user's latest message, whatever the Profile says."""

import pytest

from chat.V2.agent.contracts import ConversationMessage, MessageContext
from chat.V2.agent.prompt_pipeline import build_turn_prompt
from chat.V2.personalization.signals import message_script
from chat.V2.prompts.prompt_fragments import REPLY_LANGUAGE_NOTES, build_prompt

PROFILE = "# Reply language\nYou write in Hebrew."


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Who was Hillel?", "other"),
        ("¿Quién fue Hillel?", "other"),
        ("מי היה הלל?", "he"),
        ('מה אומר רש"י על הפסוק הראשון?', "he"),
        ('What does "בראשית ברא אלהים את השמים ואת הארץ" mean?', "other"),
        ("explain “והיה כי יביאך אל ארץ הכנעני”", "other"),
        ('"בראשית ברא אלהים"', "he"),
        ("what does 'והיה כי יביאך' mean", "other"),
        ('Rashi (רש"י) on Gen 1:1', "other"),
        ("what does בראשית mean", "other"),
        ("שלום, רציתי לשאול על Rashi", "he"),
        ("Привет, кто такой Гиллель?", "other"),
        ("yes", "other"),
        ("123?", None),
        ("", None),
    ],
)
def test_message_script(text, expected):
    assert message_script(text) == expected


def prompt(*messages, profile=PROFILE, instructions=None):
    return build_turn_prompt(
        messages=[ConversationMessage(role=r, content=c) for r, c in messages],
        core_prompt="CORE",
        context=MessageContext(profile_text=profile, instructions_text=instructions),
    ).full_prompt


def test_note_follows_the_latest_user_message_not_the_profile_or_history():
    text = prompt(("user", "מי היה הלל?"), ("assistant", "הלל היה חכם."), ("user", "And Shammai?"))
    assert REPLY_LANGUAGE_NOTES["other"] in text
    assert REPLY_LANGUAGE_NOTES["he"] not in text
    # after the Profile and right before the conversation
    assert text.index(PROFILE) < text.index("REPLY LANGUAGE") < text.index("User: מי היה")


def test_hebrew_message_gets_the_hebrew_note():
    text = prompt(("user", "Hi"), ("assistant", "Hello"), ("user", "מי היה הלל?"))
    assert REPLY_LANGUAGE_NOTES["he"] in text and REPLY_LANGUAGE_NOTES["other"] not in text


def test_note_comes_with_instructions_alone_too():
    assert "REPLY LANGUAGE" in prompt(("user", "Hi"), profile=None, instructions="Be brief.")


def test_unpersonalized_prompt_is_unchanged():
    for script in ("he", "other", None):
        assert build_prompt("User: Hi", core_prompt="C", message_script=script) == build_prompt(
            "User: Hi", core_prompt="C"
        )


def test_no_note_without_personalization_or_when_unclear():
    assert "REPLY LANGUAGE" not in prompt(("user", "Who was Hillel?"), profile=None)
    assert "REPLY LANGUAGE" not in prompt(("user", "123?"))
