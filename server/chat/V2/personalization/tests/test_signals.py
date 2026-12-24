import pytest

from chat.V2.personalization.signals import (
    detect_language,
    hebrew_ratio,
    is_sensitive,
    session_language,
)


def test_hebrew_ratio():
    assert hebrew_ratio("hello") == 0.0
    assert hebrew_ratio("שלום") == 1.0
    assert hebrew_ratio("12345 ...") == 0.0
    assert hebrew_ratio("שלום hello") == pytest.approx(4 / 9)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("What does Rashi say on Genesis 1:1?", "en"),
        ("מה רש״י אומר על בראשית א׳ א׳?", "he"),
        ("מה זה sugya בגמרא", "mixed"),
        ("explain the word דעת please, and also what it means in Berakhot", "en"),
        ("What is בראשית?", "mixed"),
        ("12345 !!!", None),
        ("", None),
    ],
)
def test_detect_language(text, expected):
    assert detect_language(text) == expected


def test_session_language_is_majority_and_tie_is_mixed():
    assert session_language(["hello there", "what is a sugya", "שלום עולם"]) == "en"
    assert session_language(["שלום עולם", "מה זה סוגיה", "hello"]) == "he"
    assert session_language(["hello", "שלום"]) == "mixed"
    assert session_language(["123", ""]) is None


@pytest.mark.parametrize(
    "text",
    [
        "My mother passed away last week, what is the order of shiva?",
        "I am sitting shiva for my father",
        "I was diagnosed with cancer and want to know about healing prayers",
        "I am considering conversion to Judaism, what is giyur?",
        "Is a mamzer allowed to marry?",
        "My friend is an agunah, what can she do?",
        "אבא שלי נפטר ואני אומר קדיש על אבי",
        "ישבתי שבעה אחרי הלוויה",
        "אובחנתי עם סרטן",
        "אני בתהליך גיור",
        "האם ממזר יכול להתחתן?",
    ],
)
def test_is_sensitive_flags(text):
    assert is_sensitive(text)


@pytest.mark.parametrize(
    "text",
    [
        "What does Rashi say on Genesis 1:1?",
        "Show me the sugya about the ox that gores",
        "בראשית ברא אלהים, מה פירוש המילה ברא?",
        "Teach me the seven days of creation",
    ],
)
def test_is_sensitive_passes_ordinary_study(text):
    assert not is_sensitive(text)
