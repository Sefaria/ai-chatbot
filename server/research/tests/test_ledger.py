"""The source ledger: every opened passage in full, and where a cited ref is in it."""

import asyncio
import logging
import time
from dataclasses import replace

import pytest
from asgiref.sync import async_to_sync

from research.backends.base import NotFound, Passage, Segment, Version, source_only
from research.category import Categories
from research.ledger import Ledger
from research.models import ResearchRun
from research.tests.helpers import make_run
from research.tests.sefaria_fixtures import backend
from research.trail import Trail

pytestmark = pytest.mark.django_db


async def _read(*refs):
    search, _ = backend()
    return [await search.read(ref) for ref in refs]


@pytest.fixture
def passages():
    return dict(
        zip(
            ("segment", "section", "spanning"),
            async_to_sync(_read)("Genesis 1:1", "Berakhot 2a", "Genesis 1:31-2:2"),
            strict=True,
        )
    )


def test_saves_every_version_in_full_and_counts_refs(passages):
    run = make_run()
    ledger = Ledger(run)

    ledger.save(passages["section"])
    ledger.save(passages["segment"])
    ledger.save(passages["section"])

    assert run.sources.count() == 4
    assert ledger.count() == 2
    assert ResearchRun.objects.get(pk=run.pk).sources_read == 2
    assert ledger.opened() == [
        ("Berakhot 2a", "ברכות ב׳ א"),
        ("Genesis 1:1", "בראשית א׳:א׳"),
    ]
    hebrew = run.sources.get(ref="Berakhot 2a", language="he")
    assert hebrew.text == passages["section"].versions[0].text
    assert len(hebrew.text) > 200


def test_finds_a_passage_a_segment_and_a_range(passages):
    ledger = Ledger(make_run())
    ledger.save(passages["section"])

    whole = ledger.find("Berakhot 2a")
    segment = ledger.find("berakhot.2a.2")
    span = ledger.find("Berakhot 2a:2-3")

    assert whole.ref == "Berakhot 2a"
    assert [v.language for v in whole.versions] == ["he", "en"]
    assert segment.ref == "Berakhot 2a:2"
    assert segment.he_ref == "ברכות ב׳ א:ב׳"
    assert segment.versions[1].text == "And the Sages say: Until midnight."
    assert span.ref == "Berakhot 2a:2-3"
    assert span.versions[1].text.startswith("And the Sages")
    assert span.versions[1].text.endswith("Until dawn.")
    assert ledger.find("ברכות ב׳ א").ref == "Berakhot 2a"


@pytest.mark.parametrize(
    "ref",
    ["Berakhot 2b", "Berakhot 2a:4", "Berakhot 2a:2-9", "Berakhot 2", "Berakhot 2a:11", ""],
)
def test_a_ref_that_was_not_opened_is_not_found(passages, ref):
    ledger = Ledger(make_run())
    ledger.save(passages["section"])

    assert ledger.find(ref) is None


def test_another_run_sees_nothing(passages):
    Ledger(make_run()).save(passages["section"])
    other = Ledger(make_run())

    assert other.find("Berakhot 2a") is None
    assert other.count() == 0


def test_the_category_is_kept_with_the_passage_and_every_segment_of_it(passages):
    ledger = Ledger(make_run())
    ledger.save(passages["section"])
    ledger.save(replace(passages["section"], category=""))  # read again, and not learnt

    for ref in ("Berakhot 2a", "Berakhot 2a:2", "Berakhot 2a:2-3"):
        assert ledger.find(ref).category == "Talmud"


def looked_up(*refs, fails=()):
    """The category `Categories` gives each ref of a read that returns that ref."""

    async def read(ref):
        if ref in fails:
            raise NotFound(ref)
        return Passage(ref, "", [], 0)

    async def all_of_them():
        categories = Categories("https://www.sefaria.org.il")
        found = []
        for ref in refs:
            try:
                found.append((await categories.read(read, ref)).category)
            except NotFound:
                found.append(None)
        await categories.close()
        return found

    return async_to_sync(all_of_them)()


def test_one_lookup_for_each_book_on_the_sefaria_of_the_run(category_lookups):
    refs = ["Berakhot 2a", "berakhot.3b.4", "Berakhot 4a:1-3", "Rashi on Berakhot 2a:1:1"]

    assert looked_up(*refs) == ["Talmud"] * 4
    assert category_lookups.requests == [
        (
            "https://www.sefaria.org.il",
            "api/v3/texts/Berakhot%202a",
            {"version": "primary"},
        ),
        (
            "https://www.sefaria.org.il",
            "api/v3/texts/Rashi%20on%20Berakhot%202a%3A1%3A1",
            {"version": "primary"},
        ),
    ]


def test_a_ref_that_could_not_be_read_does_not_settle_its_book(category_lookups):
    assert looked_up("Berakhot 99a", "Berakhot 2a", fails=["Berakhot 99a"]) == [None, "Talmud"]


@pytest.mark.parametrize("answer", ["slow", "failing", [], {}, {"primary_category": 7}, "long"])
def test_a_lookup_that_is_slow_or_wrong_leaves_no_category(
    category_lookups, monkeypatch, caplog, answer
):
    monkeypatch.setattr("research.category.LOOKUP_SECONDS", 0.05)

    async def respond():
        if answer == "slow":
            await asyncio.sleep(30)
        if answer == "failing":
            raise RuntimeError("Berakhot 2a")
        return {"primary_category": "x" * 51} if answer == "long" else answer

    category_lookups.answer = respond
    started = time.monotonic()

    with caplog.at_level(logging.DEBUG):
        assert looked_up("Berakhot 2a", "Berakhot 3a") == ["", ""]

    assert time.monotonic() - started < 5
    assert len(category_lookups.requests) == 2  # once for each read, and no retry
    assert "Berakhot" not in caplog.text


def test_a_failed_lookup_is_asked_again_by_the_next_passage_of_the_book(category_lookups):
    answers = iter([{}, {"primary_category": "Talmud"}])

    async def respond():
        return next(answers)

    category_lookups.answer = respond

    assert looked_up("Berakhot 2a", "Berakhot 3a", "Berakhot 4a") == ["", "Talmud", "Talmud"]


def test_links_use_the_sefaria_of_the_run():
    assert Ledger(make_run()).base_url == "https://www.sefaria.org"
    run = make_run(sefaria_base_url="https://www.sefaria.org.il/")
    assert Ledger(run).base_url == "https://www.sefaria.org.il"


def opened(he_ref, ref, *segment_refs):
    """A ledger holding one passage, its segments with these refs."""
    ledger = Ledger(make_run())
    segments = [Segment(r, "מילים") for r in segment_refs]
    ledger.save(Passage(ref, he_ref, [Version("", "he", "rtl", segments)], len(segments), False))
    return ledger


@pytest.mark.parametrize(
    "ref, he_ref, segments, cited, expected",
    [
        # A page or chapter: the segment's name is the section's and its own number
        ("Berakhot 2a", "ברכות ב׳ א", ["Berakhot 2a:3"], "Berakhot 2a:3", "ברכות ב׳ א:ג׳"),
        (
            "Genesis 1",
            "בראשית א׳",
            ["Genesis 1:15", "Genesis 1:16"],
            "Genesis 1:15-16",
            "בראשית א׳:ט״ו-ט״ז",
        ),
        # A range inside one section
        (
            "Ketubot 105a:7-9",
            "כתובות ק״ה א:ז׳-ט׳",
            ["Ketubot 105a:7", "Ketubot 105a:8", "Ketubot 105a:9"],
            "Ketubot 105a:8",
            "כתובות ק״ה א:ח׳",
        ),
        ("Zohar 1:15a", "זוהר א׳:ט״ו א", ["Zohar 1:15a:5"], "Zohar 1:15a:5", "זוהר א׳:ט״ו א:ה׳"),
        # A hyphen in a book's Hebrew title is not a range
        ("Book 2", "ספר אבן-עזרא ב׳", ["Book 2:4"], "Book 2:4", "ספר אבן-עזרא ב׳:ד׳"),
        (
            "Book 2:4-5",
            "ספר אבן-עזרא ב׳:ד׳-ה׳",
            ["Book 2:4", "Book 2:5"],
            "Book 2:5",
            "ספר אבן-עזרא ב׳:ה׳",
        ),
        # A single segment keeps the name it came with
        ("Genesis 1:1", "בראשית א׳:א׳", ["Genesis 1:1"], "Genesis 1:1", "בראשית א׳:א׳"),
    ],
)
def test_a_cited_segment_has_its_own_hebrew_name_or_none(ref, he_ref, segments, cited, expected):
    assert opened(he_ref, ref, *segments).find(cited).he_ref == expected


@pytest.mark.parametrize(
    "he_ref, expected",
    [
        ("בראשית א׳:ט״ו", "בראשית א׳:ט״ו-ט״ז"),
        # A name that does not end with the line's number can't be made into a range's
        ("בראשית א׳, פסוק ראשון", ""),
    ],
)
def test_a_range_of_lines_read_one_by_one_is_named_from_the_first(he_ref, expected):
    ledger = opened(he_ref, "Genesis 1:15", "Genesis 1:15")
    segments = [Segment("Genesis 1:16", "מילים")]
    ledger.save(
        Passage("Genesis 1:16", "בראשית א׳:ט״ז", [Version("", "he", "rtl", segments)], 1, False)
    )

    assert ledger.find("Genesis 1:15-16").he_ref == expected


def test_a_segment_takes_its_name_from_whichever_read_gives_one():
    ledger = opened("ברכות ב׳ א-ברכות ב׳ ב", "Berakhot 2a-2b", "Berakhot 2a:3", "Berakhot 2b:3")
    segments = [Segment("Berakhot 2a:3", "מילים")]
    ledger.save(
        Passage("Berakhot 2a", "ברכות ב׳ א", [Version("", "he", "rtl", segments)], 1, False)
    )

    assert ledger.find("Berakhot 2a:3").he_ref == "ברכות ב׳ א:ג׳"


GUIDE = "Guide for the Perplexed"
MT = "Mishneh Torah"
MT_HE = "משנה תורה, הלכות"
ABARBANEL = f"Abarbanel on {GUIDE}, A Short Treatise on the Secrets of the Guide"


def both_ends(book, first, last):
    """A ranged Hebrew name as Sefaria writes it, the book named on both sides."""
    return f"{book} {first}-{book} {last}"


@pytest.mark.parametrize(
    "ref, he_ref, cited, expected",
    [
        # A range within a chapter
        (
            f"{MT}, Repentance 8:1-3",
            both_ends(f"{MT_HE} תשובה", "ח׳:א׳", "ח׳:ג׳"),
            f"{MT}, Repentance 8:2",
            f"{MT_HE} תשובה ח׳:ב׳",
        ),
        (
            f"{MT}, Kings and Wars 12:1-5",
            both_ends(f"{MT_HE} מלכים ומלחמות", "י״ב:א׳", "י״ב:ה׳"),
            f"{MT}, Kings and Wars 12:1",
            f"{MT_HE} מלכים ומלחמות י״ב:א׳",
        ),
        (
            f"{GUIDE}, Part 2 42:1-3",
            both_ends("מורה נבוכים, חלק ב'", "מ״ב:א׳", "מ״ב:ג׳"),
            f"{GUIDE}, Part 2 42:1",
            "מורה נבוכים, חלק ב' מ״ב:א׳",
        ),
        (
            "Gevia Kesef 15:13-17",
            both_ends("גביע כסף", "ט״ו:י״ג", "ט״ו:י״ז"),
            "Gevia Kesef 15:16",
            "גביע כסף ט״ו:ט״ז",
        ),
        # A range at depth 3
        (
            "Rambam on Mishnah Sanhedrin 10:1:11-14",
            both_ends('רמב"ם על משנה סנהדרין', "י׳:א׳:י״א", "י׳:א׳:י״ד"),
            "Rambam on Mishnah Sanhedrin 10:1:12",
            'רמב"ם על משנה סנהדרין י׳:א׳:י״ב',
        ),
        # A range of top sections
        (
            "Iggerot HaRambam, Iggeret Kanaut 54-60",
            both_ends('איגרות הרמב"ם, איגרת קנאות', "נ״ד", "ס׳"),
            "Iggerot HaRambam, Iggeret Kanaut 55",
            'איגרות הרמב"ם, איגרת קנאות נ״ה',
        ),
        # A named section, with no number of its own
        (
            f"{GUIDE}, Part 1, Introduction",
            "מורה נבוכים, חלק א', הקדמה",
            f"{GUIDE}, Part 1, Introduction 8",
            "מורה נבוכים, חלק א', הקדמה ח׳",
        ),
        (
            f"{GUIDE}, Letter to R Joseph son of Judah",
            'מורה נבוכים, איגרת אל ר\' יוסף ש"ץ ב"ר יהודה',
            f"{GUIDE}, Letter to R Joseph son of Judah 3",
            'מורה נבוכים, איגרת אל ר\' יוסף ש"ץ ב"ר יהודה ג׳',
        ),
        (
            ABARBANEL,
            "אברבנאל על מורה נבוכים, באור סוד ספר מורה נבוכים",
            f"{ABARBANEL} 45",
            "אברבנאל על מורה נבוכים, באור סוד ספר מורה נבוכים מ״ה",
        ),
        # A number that is part of the node's name, not of an address
        (
            "Sefer HaIkkarim, Maamar 1",
            "ספר העקרים, מאמר א",
            "Sefer HaIkkarim, Maamar 1 2",
            "ספר העקרים, מאמר א ב׳",
        ),
        # A range over chapters
        (
            "Genesis 1:31-2:2",
            both_ends("בראשית", "א׳:ל״א", "ב׳:ב׳"),
            "Genesis 2:1",
            "בראשית ב׳:א׳",
        ),
        ("Genesis 1-2", both_ends("בראשית", "א׳", "ב׳"), "Genesis 2:3", "בראשית ב׳:ג׳"),
        ("Berakhot 2a-2b", both_ends("ברכות", "ב׳ א", "ב׳ ב"), "Berakhot 2b:3", "ברכות ב׳ ב:ג׳"),
        # A child with a name of its own is not known from its parent's
        (
            f"Narboni on {GUIDE}, Introduction",
            "נרבוני על מורה נבוכים, הקדמה",
            f"Narboni on {GUIDE}, Introduction, Author's Introduction 2",
            "",
        ),
        # The two addresses don't line up
        ("Genesis 1-2", both_ends("בראשית", "א׳", "ג׳"), "Genesis 2:3", ""),
        ("Genesis 1", "בראשית ב׳", "Genesis 1:3", ""),
        ("Book, Introduction", "ספר, הקדמה א׳", "Book, Introduction 2", ""),
    ],
)
def test_a_part_of_a_range_or_named_section_is_named_from_its_address(ref, he_ref, cited, expected):
    assert opened(he_ref, ref, cited).find(cited).he_ref == expected


@pytest.mark.parametrize(
    "ref, he_ref, expected",
    [
        (
            f"{MT}, Repentance 8:1-3",
            both_ends(f"{MT_HE} תשובה", "ח׳:א׳", "ח׳:ג׳"),
            f"{MT_HE} תשובה ח׳:א׳-ג׳",
        ),
        ("Genesis 1:31-2:2", both_ends("בראשית", "א׳:ל״א", "ב׳:ב׳"), "בראשית א׳:ל״א-ב׳:ב׳"),
        ("Genesis 1-2", both_ends("בראשית", "א׳", "ב׳"), "בראשית א׳-ב׳"),
        ("Berakhot 2a-2b", both_ends("ברכות", "ב׳ א", "ב׳ ב"), "ברכות ב׳ א-ב׳ ב"),
        # Already short, or not understood: left as it came
        ("Ketubot 105a:7-9", "כתובות ק״ה א:ז׳-ט׳", "כתובות ק״ה א:ז׳-ט׳"),
        ("Genesis 1-2", "בראשית, פרק ראשון-שני", "בראשית, פרק ראשון-שני"),
    ],
)
def test_a_ranged_hebrew_name_names_its_book_once(ref, he_ref, expected):
    ledger = opened(he_ref, ref, "Somewhere 1:1")
    trail = Trail(ledger)

    assert ledger.find(ref).he_ref == expected
    assert trail.he(ref) == expected
    trail.name(ref, he_ref)  # as a search or a link list gives it
    assert trail.he(ref) == expected


# --- What the ledger holds is what was shown, over every read ---

# (Hebrew, English) of each line; the second has no source
ODD = {"Odd 1:1": ("אחת", "One."), "Odd 1:2": ("", "Two only."), "Odd 1:3": ("שלש", "Three.")}
READS = {
    "Odd 1:1": ["Odd 1:1"],
    "Odd 1:2": ["Odd 1:2"],
    "Odd 1:3": ["Odd 1:3"],
    "Odd 1:1-2": ["Odd 1:1", "Odd 1:2"],
    "Odd 1": list(ODD),
}


def shown(ref, translation=False, cut=None):
    """A read of `ref` as a backend gives it, ended after `cut` lines."""
    lines = READS[ref][:cut]
    versions = [
        Version(f"{language} text", language, "", [Segment(r, ODD[r][i]) for r in lines])
        for i, language in enumerate(("he", "en"))
        if any(ODD[r][i] for r in lines)
    ]
    if not translation:
        versions, _ = source_only(versions)
    return Passage(ref, "", versions, len(READS[ref]), cut=cut is not None)


ORDERS = {
    "a line, then its chapter with translation": [("Odd 1:1",), ("Odd 1", True)],
    "a chapter with translation, then a line": [("Odd 1", True), ("Odd 1:1",)],
    "a chapter, then a line with translation": [("Odd 1",), ("Odd 1:1", True)],
    "a line with translation, then its chapter": [("Odd 1:1", True), ("Odd 1",)],
    "a range, then its chapter": [("Odd 1:1-2", True), ("Odd 1",)],
    "a chapter, then a range": [("Odd 1",), ("Odd 1:1-2", True)],
    "the same ref, with and without": [("Odd 1", True), ("Odd 1",)],
    "the same ref, without and with": [("Odd 1",), ("Odd 1", True)],
    "line by line": [("Odd 1:1",), ("Odd 1:2",), ("Odd 1:3", True)],
    "line by line, backwards": [("Odd 1:3",), ("Odd 1:2",), ("Odd 1:1",)],
    "a cut chapter, then the rest": [("Odd 1", False, 1), ("Odd 1:2",), ("Odd 1:3", True)],
    "the rest, then a cut chapter": [("Odd 1:3",), ("Odd 1", True, 1)],
    "a cut chapter, then the whole": [("Odd 1", True, 1), ("Odd 1",)],
    "a whole chapter, then a cut one": [("Odd 1", True), ("Odd 1", False, 1)],
    "a cut range, then the rest": [("Odd 1:1-2", True, 1), ("Odd 1:2",)],
}
CITED = ["Odd 1:1", "Odd 1:2", "Odd 1:3", "Odd 1:1-2", "Odd 1:1-3", "Odd 1"]


def held(opened_):
    return None if opened_ is None else [(v.language, v.text) for v in opened_.versions]


def expected(reads, cited):
    """The rule, said again from the reads: each version has, of the cited lines, those some
    read showed of it, in order."""
    passages = [shown(*read) for read in reads]
    seen = {
        (v.language, s.ref): s.text
        for p in passages
        for v in p.versions
        for s in v.segments
        if s.text
    }
    lines = {ref for _, ref in seen}
    if cited in [p.ref for p in passages]:
        under = [r for r in ODD if cited == "Odd 1" or r in READS[cited]]
    else:
        # Not opened as such: known only when every line of it was
        under = [r for r in ODD if r in READS.get(cited, list(ODD))]
        if cited == "Odd 1" or not set(under) <= lines:
            return None
    versions = [
        (language, "\n".join(seen[language, r] for r in under if (language, r) in seen))
        for language in ("he", "en")
    ]
    return [(language, text) for language, text in versions if text]


@pytest.mark.parametrize("reads", ORDERS.values(), ids=ORDERS)
def test_the_ledger_returns_what_was_shown_whatever_the_order(reads):
    run = make_run()
    ledger = Ledger(run)
    for read in reads:
        ledger.save(shown(*read))

    for cited in CITED:
        wanted = expected(reads, cited)
        assert held(ledger.find(cited)) == wanted, cited
        assert held(Ledger(run).find(cited)) == wanted, f"{cited}, on a resumed run"


def test_a_shorter_text_of_a_line_never_takes_the_place_of_a_longer_one():
    ledger = Ledger(make_run())
    for ref, text in (("Long 1", "all of the line"), ("Long 1:1", "all"), ("Long 1", "")):
        version = Version("v", "he", "rtl", [Segment("Long 1:1", text)])
        ledger.save(Passage(ref, "", [version], 1))

    assert held(ledger.find("Long 1:1")) == [("he", "all of the line")]
    assert held(ledger.find("Long 1")) == [("he", "all of the line")]


def test_another_version_of_the_same_language_stays_apart():
    ledger = Ledger(make_run())
    for ref, title in (("Two 1:1", "first"), ("Two 1", "second")):
        version = Version(title, "en", "ltr", [Segment("Two 1:1", f"the {title}")])
        ledger.save(Passage(ref, "", [version], 1))

    for cited in ("Two 1:1", "Two 1"):
        versions = ledger.find(cited).versions
        assert [(v.version_title, v.text) for v in versions] == [
            ("first", "the first"),
            ("second", "the second"),
        ]


def test_lines_with_no_ref_of_their_own_are_not_taken_for_each_other():
    ledger = Ledger(make_run())
    for ref, words in (("A", ("א", "ב")), ("B", ("ג", "ד"))):
        version = Version("", "he", "rtl", [Segment("", word) for word in words])
        ledger.save(Passage(ref, "", [version], 2))

    assert held(ledger.find("A")) == [("he", "א\nב")]
    assert held(ledger.find("B")) == [("he", "ג\nד")]
