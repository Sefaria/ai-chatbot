"""The quote check: the same normalising on both sides, footnotes never counted as text."""

import random

import pytest

from research.quotes import found, inline_quotes, normalise, plain_text

VERSE = "<big>בְּ</big>רֵאשִׁ֖ית בָּרָ֣א אֱלֹהִ֑ים אֵ֥ת הַשָּׁמַ֖יִם וְאֵ֥ת הָאָֽרֶץ׃"
FOOTNOTED = (
    'When God began to create<sup class="footnote-marker">a</sup>'
    '<i class="footnote"><b>When God began</b> Others read <i>otherwise</i>.</i> heaven and earth'
)


@pytest.mark.parametrize(
    "quote",
    [
        "בראשית ברא אלהים",
        "בְּרֵאשִׁית בָּרָא",
        "את השמים ואת הארץ",
        "בראשית ... הארץ",
        "בראשית […] השמים … הארץ",
    ],
)
def test_hebrew_quote_is_found_without_vowels_or_cantillation(quote):
    assert found(quote, VERSE)


@pytest.mark.parametrize(
    "quote",
    [
        "",
        "...",
        "ברא בראשית",
        "הארץ ... בראשית",
        "ראשית ברא",
        "בראשית ברא אדם",
    ],
)
def test_wrong_quote_is_not_found(quote):
    assert not found(quote, VERSE)


def test_maqaf_separates_words_and_gershayim_are_ignored():
    assert found("את כל אשר", "אֶת־כׇּל־אֲשֶׁ֣ר")
    assert found('אמר רש"י', "אָמַר רַשִׁ״י")
    assert found("ואמר רשי", 'וְאָמַר רש"י')


def test_footnotes_and_their_markers_are_stripped():
    assert plain_text(FOOTNOTED) == "When God began to create heaven and earth"
    assert found("began to create heaven and earth", FOOTNOTED)
    assert not found("Others read otherwise", FOOTNOTED)


def test_unclassed_marker_before_a_footnote_is_stripped():
    assert plain_text('light<sup>1</sup><i class="footnote">note</i> shone') == "light shone"


def test_section_markers_entities_and_breaks():
    text = 'טוֹב׃&nbsp;<span class="mam-spi-pe">{פ}</span><br>ויכלו&thinsp;<small>׀</small>'
    assert found("טוב ויכלו", text)
    assert "פ" not in plain_text(text)


def test_footnote_text_cannot_be_smuggled_through_a_quote():
    quote = 'began to create <i class="footnote">and then some</i>'
    assert plain_text(quote) == "began to create"


def test_inline_quotes_of_four_words_or_more():
    prose = 'He calls it "a time of great mercy" and "a gift", or «זמן של רחמים גדולים».'
    assert inline_quotes(prose) == ["זמן של רחמים גדולים", "a time of great mercy"]


ALPHABET = list("אבגדהוזחטיכלמנסעפצקרשתךםןףץabcXYZİß012 ") + [
    "ָ",
    "ּ",
    "֑",
    "־",
    "׀",
    "׃",
    "״",
    "׳",
    '"',
    "'",
    ".",
    ",",
    "…",
    "‏",
    "<b>",
    "</b>",
    "<br>",
    "&nbsp;",
]


def _random_texts(count=300):
    rng = random.Random(7)
    for _ in range(count):
        yield rng, "".join(rng.choice(ALPHABET) for _ in range(rng.randint(0, 60)))


def test_property_normalise_is_idempotent_and_clean():
    for _, text in _random_texts():
        once = normalise(text)
        assert normalise(once) == once
        assert once == " ".join(once.split())
        assert all(c.isalnum() or c == " " for c in once)


def test_property_any_run_of_words_is_found():
    for rng, text in _random_texts():
        words = normalise(text).split()
        if not words:
            continue
        start = rng.randrange(len(words))
        end = rng.randint(start + 1, len(words))
        assert found(" ".join(words[start:end]), text)
        assert found(f"{words[0]} ... {words[-1]}", text) or len(words) == 1


def test_property_a_word_that_is_not_there_is_not_found():
    for _, text in _random_texts():
        words = normalise(text).split()
        assert not found(" ".join([*words, "qqqq"]), text)
