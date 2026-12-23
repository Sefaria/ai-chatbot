"""The quote check: the same normalising on both sides, footnotes never counted as text."""

import random
import time

import pytest

from research.quotes import (
    MIN_NEAR_WORDS,
    _words,
    found,
    inline_quotes,
    near,
    normalise,
    plain_text,
)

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


@pytest.mark.parametrize("mark", ['"', "״"])
@pytest.mark.parametrize("prefix", ["", "ש", "ו", "וש", "וכש", "שֶׁ"])
@pytest.mark.parametrize(
    "quote",
    ["זמן של רחמים גדולים", "ה' הוא זמן רחמים", "בְּרֵאשִׁית היה זמן רחמים", 'אמר רשב"י זמן רחמים'],
)
def test_inline_quotes_after_an_attached_prefix(prefix, mark, quote):
    quote = quote.replace('"', mark)
    assert inline_quotes(f"הזוהר אומר {prefix}{mark}{quote}{mark}, ולכן") == [quote]


@pytest.mark.parametrize(
    "prose",
    [
        'יש כ"ד שעות ביום כמו שאמרו חכמים"',
        'בש"ס מצאנו דעות רבות מאוד, וכן בכ"ץ',
        "ה״מ בזמן שיש שם עדים אבל״ לא",
        'שו"ת הרשב"א חלק א סימן ט ועוד רמב"ם שם',
    ],
)
def test_an_abbreviation_does_not_open_a_quote(prose):
    assert inline_quotes(prose) == []


@pytest.mark.parametrize(
    "prose",
    [
        'לפי הדו"חות שהוגשו, החכמים אמרו ש"זמן של רחמים" הוא.',
        'בדו"חות ובשו"תים רבים נאמר ש"רחמים" גדולים',
    ],
)
def test_an_inflected_abbreviation_does_not_swallow_the_words_after_it(prose):
    assert inline_quotes(prose) == []


@pytest.mark.parametrize(
    "prose,quote",
    [
        ('נאמר "אמר לו הרב ״לך לשלום״ והלך לביתו" שם', "אמר לו הרב ״לך לשלום״ והלך לביתו"),
        ('נאמר "כך פירש רַשִׁ״י את הפסוק הזה" שם', "כך פירש רַשִׁ״י את הפסוק הזה"),
        ('נאמר "כך פירש רַשִׁ"י את הפסוק הזה" שם', 'כך פירש רַשִׁ"י את הפסוק הזה'),
        ('אמרו ש־"כל אדם חייב בדבר הזה"', "כל אדם חייב בדבר הזה"),
        ("אמרו ה־״כל אדם חייב בדבר הזה״", "כל אדם חייב בדבר הזה"),
    ],
)
def test_inline_quotes_with_marks_inside_or_after_a_maqaf(prose, quote):
    assert quote in inline_quotes(prose)


def test_an_abbreviation_does_not_hide_the_quote_after_it():
    prose = 'בש"ס כתוב "זמן של רחמים גדולים" וכן בכ"ד מקומות'
    assert inline_quotes(prose) == ["זמן של רחמים גדולים"]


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


def test_property_near_matching_reads_the_same_words_as_the_check():
    for _, text in _random_texts():
        plain = plain_text(text)
        words = _words(plain)
        assert [w.text for w in words] == normalise(plain).split()
        assert all(0 <= w.start < w.end <= len(plain) for w in words)


def test_property_a_word_that_is_not_there_is_not_found():
    for _, text in _random_texts():
        words = normalise(text).split()
        assert not found(" ".join([*words, "qqqq"]), text)


# --- Near matches: the quote is replaced by the source's own words ---

# Public domain Sefaria texts, and the almost-right quotes a model made of them.
RAN = (
    'ולענין - הלכה קיימא לן הכי דעל המדרש לא שרי למשקל מיהו ה"מ שכר לימוד אבל אגר בטלה '
    "שרי והכי איתא בירושלמי דגרסינן התם יכול אף על מקרא ותרגום כן שכר בטלן הם נוטלין:"
)
SHULCHAN_5 = (
    "ילמד לאחרים בחנם ומה שנהגו האידנא ללמד הכל בשכר אם אין לו במה להתפרנס שרי ואפי' יש לו "
    "אם הוא שכר בטלה דמוכח שמניח כל עסקיו ומשאו ומתנו שרי (וכל חידושי סופרים מותר)"
)
SHULCHAN_21 = (
    'ויש אומרים דאפילו בבריא מותר (בית יוסף בשם תשובת רשב"ץ) ולכן נהגו בכל מקומות ישראל '
    "שהרב של עיר יש לו הכנסה וספוק מאנשי העיר כדי שלא יצטרך לעסוק במלאכה בפני הבריות "
    "ויתבזה התורה בפני ההמון (אברבנאל בפירוש מסכת אבות)"
)
ARUKH_39 = (
    "ושיספיקו לו. וכן אם הציבור אין רצונם ואין כבודם שהחכם יעסוק במלאכה או במסחור – וודאי "
    "שמותר לו לקבל מהציבור, בכדי שיהיה לו במה להחיות נפשו. וכמו גוזרי גזירות בירושלים"
)
ARUKH_40 = (
    "ורבים וגדולים תפסו בכוונתו שאוסר לגמרי ליטול ממון בעד הרבנות. והשיגו עליו בחוזק יד "
    "וכתבו שאם היו נוהגין כן – כבר נשתכחה תורה מישראל. ועל ידי ההספקות – יגדיל תורה "
    'ויאדיר (בית יוסף). והתשב"ץ האריך לחלוק עליו'
)
NEAR_MISSES = {
    "an opened abbreviation and an omission": (
        "ולענין הלכה קיימא לן הכי דעל המדרש לא שרי למשקל מיהו הני מילי שכר לימוד אבל אגר "
        "בטלה שרי והכי איתא בירושלמי... שכר בטלן הם נוטלין",
        RAN,
        'ולענין - הלכה קיימא לן הכי דעל המדרש לא שרי למשקל מיהו ה"מ שכר לימוד אבל אגר בטלה '
        "שרי והכי איתא בירושלמי ... שכר בטלן הם נוטלין",
    ),
    "a prefix letter": (
        "מה שנהגו האידנא ללמד הכל בשכר אם אין לו במה להתפרנס שרי ואפי' יש לו אם הוא שכר "
        "בטלה דמוכח שמניח כל עסקיו ומשאו ומתנו שרי",
        SHULCHAN_5,
        SHULCHAN_5[SHULCHAN_5.index("ומה") : SHULCHAN_5.index(" (וכל")],
    ),
    "a prefix letter and an abbreviation written out": (
        "מה שנהגו האידנא ללמד הכל בשכר אם אין לו במה להתפרנס שרי ואפילו יש לו אם הוא שכר "
        "בטלה דמוכח שמניח כל עסקיו ומשאו ומתנו שרי",
        SHULCHAN_5,
        SHULCHAN_5[SHULCHAN_5.index("ומה") : SHULCHAN_5.index(" (וכל")],
    ),
    "plene spelling, vowelled quote": (
        'וְיֵשׁ אוֹמְרִים דַּאֲפִילּוּ בְּבָרִיא מוּתָּר (בֵּית יוֹסֵף בְּשֵׁם תְּשׁוּבַת רַשְׁבָּ"ץ) וְלָכֵן נָהֲגוּ '
        "בְּכָל מְקוֹמוֹת יִשְׂרָאֵל שֶׁהָרַב שֶׁל עִיר יֵשׁ לוֹ הַכְנָסָה וְסִפּוּק מֵאַנְשֵׁי הָעִיר כְּדֵי שֶׁלֹּא "
        "יִצְטָרֵךְ לַעֲסֹק בִּמְלָאכָה",
        SHULCHAN_21,
        SHULCHAN_21[: SHULCHAN_21.index(" בפני הבריות")],
    ),
    "defective spelling": (
        "ורבים וגדולים תפסו בכונתו שאוסר לגמרי ליטול ממון בעד הרבנות. והשיגו עליו בחזק יד "
        "וכתבו שאם היו נוהגין כן – כבר נשתכחה תורה מישראל. ועל ידי ההספקות – יגדיל תורה "
        "ויאדיר (בית יוסף)",
        ARUKH_40,
        ARUKH_40[: ARUKH_40.index(". והתשב")],
    ),
}


@pytest.mark.parametrize("name", NEAR_MISSES)
def test_a_near_miss_gives_the_sources_own_words(name):
    quote, passage, expected = NEAR_MISSES[name]
    assert not found(quote, passage)

    assert near(quote, [passage]) == (expected, 0)
    assert found(expected, passage)


def test_an_extra_word_is_not_a_near_match():
    """A live run's quote opened with a word its source does not have; it goes to the repair."""
    quote = (
        "אבל אם הציבור אין רצונם ואין כבודם שהחכם יעסק במלאכה או במסחור – ודאי שמותר לו "
        "לקבל מהציבור, בכדי שיהיה לו במה להחיות נפשו"
    )

    assert near(quote, [ARUKH_39]) is None


@pytest.mark.parametrize(
    "quote,passage",
    [
        (
            "The court must pay the widow a portion from her estate today",
            "The court must pay the widow a double portion from her estate today",
        ),
        (
            "בית הדין חייב לתת לאלמנה חלק מן הנכסים של בעלה ביום הזה",
            "בית הדין חייב לתת לאלמנה חלק כפול מן הנכסים של בעלה ביום הזה",
        ),
    ],
)
def test_no_word_is_added_or_dropped(quote, passage):
    assert near(quote, [passage]) is None
    assert near(passage, [quote]) is None


@pytest.mark.parametrize("before", ['א"ל', "א״ל", 'וא"ל', "א”ל"])
def test_said_to_him_before_a_near_match_is_not_a_negation(before):
    quote = SABBATH.replace("גמורה", "וגמורה")
    assert near(quote, [f"{before} {SABBATH}"]) == (SABBATH, 0)


@pytest.mark.parametrize("before", ["אל", "ואל", 'ש"לא', 'אמר "אל', "לא"])
def test_a_negation_before_a_near_match_still_counts(before):
    quote = SABBATH.replace("גמורה", "וגמורה")
    assert near(quote, [f"{before} {SABBATH}"]) is None


COVENANT = "ועוד אמר רבי ישמעאל שדם ברית הוא קיום העולם ואין לבטלו"


@pytest.mark.parametrize(
    "quote,expected",
    [
        ("דם ברית הוא קיום", "שדם ברית הוא קיום"),
        ("עוד אמר רבי ישמעאל", "ועוד אמר רבי ישמעאל"),
        ("ישמעאל ... דם ברית הוא קיום", "ישמעאל ... שדם ברית הוא קיום"),
    ],
)
def test_a_dropped_opening_prefix_gives_the_sources_own_word(quote, expected):
    assert near(quote, [COVENANT]) == (expected, 0)


@pytest.mark.parametrize(
    "quote,passage",
    [
        ("דם ברית הוא", COVENANT),  # too short
        ("ם ברית הוא קיום", COVENANT),  # one letter is no word
        ("דם ברית היה קיום", COVENANT),
        ("אסור לאדם לאכול קודם", "כל שאסור לאדם לאכול קודם"),
        ("דם ברית הוא קיום", "לא אמרו שדם ברית הוא קיום"),
    ],
)
def test_a_dropped_opening_prefix_is_no_licence_for_more(quote, passage):
    assert near(quote, [passage]) is None


def test_a_paraphrase_is_not_a_near_match():
    passage = (
        "כל המשים על לבו. אדרבה משם ראיה דאמר הקדוש שלא יכנס להתפרנס משלו, וזה הימותו "
        "צותה תורה אינה אלא כדי שיעסוק בתורה"
    )
    quote = (
        "אנחנו ראינו כל חכמי ישראל מקודם זמן רבינו ולאחר זמנו שנוטלין פרס מהקהל... "
        "ובלא זה לא יכלו לעסוק בתורה כראוי"
    )

    assert near(quote, [passage]) is None


SABBATH = "אמר רבי יוחנן כל השומר שבת כהלכתה אין מוחלין לו על עונותיו אלא בתשובה גמורה"
EATING = "The Sages taught that a person may not eat anything before he has fed his animal"


@pytest.mark.parametrize(
    "quote,passage",
    [
        # dropped
        (SABBATH.replace("אין ", ""), SABBATH),
        (EATING.replace("may not eat", "may eat"), EATING),
        # added
        (SABBATH.replace("מוחלין", "לא מוחלין"), SABBATH),
        (EATING.replace("he has fed", "he has not fed"), EATING),
        ("לא " + SABBATH, SABBATH),
        # changed
        (SABBATH.replace("אין", "יש"), SABBATH),
        (SABBATH.replace("אין", "און"), SABBATH),
        (EATING.replace("not", "now"), EATING),
        (EATING.replace("not", "never"), EATING),
        # the negation is just before the stretch, and the quote starts with a word of its own
        ("הדבר " + SABBATH[SABBATH.index("מוחלין") :], SABBATH),
        # a ruling added or changed
        (SABBATH.replace("אלא", "אסור אלא"), SABBATH),
    ],
)
def test_a_changed_or_dropped_negation_is_not_replaced(quote, passage):
    assert not found(quote, passage)
    assert near(quote, [passage]) is None


@pytest.mark.parametrize(
    "old,new",
    [
        ("כהלכתה", "כמאמרה"),  # a wholly different word
        ("רבי", "רב"),  # too short to be a spelling variant
        ("שבת", "שבות"),  # too short
        ("גמורה", "גמורים"),  # another ending
        ("שבת כהלכתה", "כהלכתה שבת"),  # the wrong order
    ],
)
def test_other_words_are_not_replaced(old, new):
    assert near(SABBATH.replace(old, new), [SABBATH]) is None


def test_a_wholly_different_last_word_is_not_cut_off():
    assert near(SABBATH.replace("גמורה", "ובמעשים"), [SABBATH]) is None


def test_two_equal_stretches_are_not_guessed_between():
    quote = SHULCHAN_5[SHULCHAN_5.index("שנהגו") : SHULCHAN_5.index(" (וכל")].replace(
        "ואפי'", "ואפילו"
    )
    stretch = SHULCHAN_5[SHULCHAN_5.index("שנהגו") : SHULCHAN_5.index(" (וכל")]

    assert near(quote, [stretch]) == (stretch, 0)
    assert near(quote, [f"{stretch} ועוד אמרו {stretch}"]) is None
    other = stretch.replace("עסקיו", "עסקיהם")
    assert near(quote, [stretch, other]) == (stretch, 0)  # one is clearly closer
    assert near(quote, [stretch, stretch.replace("ואפי'", "ואף")]) == (stretch, 0)


def test_two_versions_with_different_words_that_match_equally_are_not_guessed_between():
    quote = SABBATH.replace("עונותיו", "עוונותיו")
    other = SABBATH.replace("עונותיו", "עוונתיו")

    assert near(quote, [SABBATH]) == (SABBATH, 0)
    assert near(quote, [other]) == (other, 0)
    assert near(quote, [SABBATH, other]) is None


def test_a_short_quote_gets_no_near_matching():
    words = SABBATH.split()
    short = words[: MIN_NEAR_WORDS - 1]
    short[1] = "ריבי"
    long = words[:MIN_NEAR_WORDS]
    long[1] = "ריבי"
    passage = SABBATH.replace("רבי", "רביי")

    assert near(" ".join(short), [passage]) is None
    assert near(" ".join(long), [passage]) is not None


def test_omissions_match_part_by_part_in_order():
    passage = "אמר רבי יוחנן כל השומר שבת כהלכתה מוחלין לו על עונותיו אפילו עבד עבודה זרה"
    first, second = "אמר רבי יוחנן", "מוחלין לו על עוונותיו אפילו עבד עבודה זרה"
    source = passage[passage.index("מוחלין") :]

    assert near(f"{first} [...] {second}", [passage]) == (f"{first} [...] {source}", 0)
    assert near(f"… {second} ...", [passage]) == (f"… {source} ...", 0)
    assert near(f"{second} ... {first}", [passage]) is None
    assert near(f"{first} ... {second} ... מילים שאינן שם", [passage]) is None


def test_an_omission_may_not_hide_a_negation_before_a_near_part():
    quote = "אמר רבי יוחנן ... מוחלין לו על עוונותיו אלא בתשובה גמורה וכו"

    assert near(quote, [SABBATH + " וכו"]) is None


ENGLISH = (
    "Rabbi Akiva says: A person should always honour his father and mother, and their "
    "judgement in the matters of the household, all the days of his life."
)


def test_english_spelling_variants():
    expected = ENGLISH[: ENGLISH.index(", all")]
    quote = expected.replace("honour", "honor").replace("judgement", "judgment")

    assert near(quote, [ENGLISH]) == (expected, 0)


def test_the_replacement_keeps_the_sources_vowels_and_punctuation():
    passage = "<big>בְּ</big>רֵאשִׁ֖ית בָּרָ֣א אֱלֹהִ֑ים אֵ֥ת הַשָּׁמַ֖יִם וְאֵ֥ת הָאָֽרֶץ׃ וְהָאָ֗רֶץ הָיְתָ֥ה תֹ֙הוּ֙ וָבֹ֔הוּ"
    quote = "בראשית ברא אלוהים את השמים ואת הארץ והארץ היתה תהו"

    text, version = near(quote, [passage])

    assert version == 0
    assert text == plain_text(passage).rsplit(" ", 1)[0]


def test_an_invented_quote_of_common_words_is_not_replaced():
    passage = " ".join([RAN, SHULCHAN_5, SHULCHAN_21, ARUKH_39, ARUKH_40])
    quote = "אם אין לו במה להתפרנס מותר לו לקבל שכר מן הציבור כדי שלא יתבטל מן התורה"

    assert near(quote, [passage]) is None


def test_a_long_quote_in_a_long_passage_is_quick():
    rng = random.Random(3)
    common = SHULCHAN_21.split() + ARUKH_40.split()
    words = " ".join(rng.choice(common) for _ in range(9000))
    passage = f"{words[:20_000]} {ARUKH_39} {ARUKH_40} {words[:20_000]}"
    quote = " ".join(f"{ARUKH_39} {ARUKH_40}".split()[:60]).replace("בכוונתו", "בכונתו")
    assert len(passage) >= 40_000 and len(quote.split()) == 60

    start = time.perf_counter()
    result = near(quote, [passage])

    assert time.perf_counter() - start < 0.8
    assert result


def test_words_that_fit_everywhere_are_given_up_on_quickly():
    """A list that repeats itself: nothing in it is one stretch, and finding that out is cheap."""
    words = ARUKH_40.split()[:8]
    passage = " ".join(words * 1200)[:40_000]
    quote = " ".join(words * 7 + words[:3] + ["אחר"])

    start = time.perf_counter()
    result = near(quote, [passage])

    assert time.perf_counter() - start < 0.8
    assert result is None


@pytest.mark.parametrize(
    "passage",
    [
        "וַיְדַבֵּ֥ר אֱלֹהִ֖ים אֵ֣ת כָּל־הַדְּבָרִ֥ים הָאֵ֖לֶּה לֵאמֹֽר׃ אָֽנֹכִ֖י יְהֹוָ֣ה אֱלֹהֶ֑יךָ",
        "וידבר אלהים את כל-הדברים האלה,לאמר.אנכי יהוה אלהיך",
    ],
)
def test_words_joined_by_a_maqaf_or_punctuation_are_still_separate_words(passage):
    quote = "וידבר אלוהים את כל הדברים האלה לאמר אנכי יהוה אלהיך"

    assert near(quote, [passage]) == (plain_text(passage), 0)
