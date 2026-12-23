"""The report: a strict shape, and nothing in it that the ledger does not bear out."""

import json
import logging
import re
from pathlib import Path

import pytest
from asgiref.sync import async_to_sync

from research.backends.base import Passage, Segment, Version
from research.ledger import Ledger
from research.report import (
    Claim,
    Finding,
    Quote,
    ReportError,
    check,
    correct,
    parse,
    parse_finding,
    partial,
    ref_url,
    to_markdown,
)
from research.tests.helpers import make_run
from research.tests.sefaria_fixtures import backend

pytestmark = pytest.mark.django_db

HEBREW = "מאימתי קורין את שמע בערבין"
MIDNIGHT = "And the Sages say: Until midnight."


@pytest.fixture
def ledger():
    async def read():
        search, _ = backend()
        return [await search.read(r) for r in ("Berakhot 2a", "Genesis 1:1")]

    ledger = Ledger(make_run())
    for passage in async_to_sync(read)():
        ledger.save(passage)
    return ledger


def claim(text="The time is discussed.", refs=("Berakhot 2a",), kind="claim"):
    return {"kind": kind, "text": text, "refs": list(refs)}


def quote(text=HEBREW, ref="Berakhot 2a:1", **extra):
    return {"kind": "quote", "text": text, "ref": ref, "translation": "", **extra}


def position(holder, refs=("Berakhot 2a",)):
    return {"holder": holder, "text": "A view.", "refs": list(refs)}


def data(items=(), **extra):
    return {
        "title": "The evening Shema",
        "short_answer": [],
        "findings": [{"heading": "The Mishnah", "items": list(items)}],
        **extra,
    }


def checked(ledger, items=(), **extra):
    result = check(parse(data(items, **extra)), ledger)
    return result.report.to_dict(), result.problems


def items_of(report):
    return [item for finding in report["findings"] for item in finding["items"]]


def test_a_sound_report_is_kept_and_links_are_built_by_code(ledger):
    report, problems = checked(
        ledger,
        [claim(refs=["berakhot.2a.2"]), quote(translation="At what hour?", translated_by="JPS")],
        short_answer=[claim()],
        disagreements=[{"topic": "Until when", "positions": [position("A"), position("B")]}],
    )

    assert problems == []
    assert report["lang"] == "en"
    assert items_of(report)[0]["refs"] == ["Berakhot 2a:2"]
    assert items_of(report)[1] == {
        "kind": "quote",
        "text": HEBREW,
        "ref": "Berakhot 2a:1",
        "translation": "At what hour?",
        "translated_by": "assistant",
    }
    assert len(report["disagreements"][0]["positions"]) == 2
    assert report["sources"][0] == {
        "ref": "Berakhot 2a",
        "he": "ברכות ב׳ א",
        "url": "https://www.sefaria.org/Berakhot.2a",
        "version": "William Davidson Edition - Vocalized Aramaic",
        "language": "he",
        "category": "Talmud",
    }
    assert [s["ref"] for s in report["sources"]] == [
        "Berakhot 2a",
        "Berakhot 2a:2",
        "Berakhot 2a:1",
    ]
    assert report["stats"] == {"sources": 3, "minutes": 0}
    assert report["partial"] is False


def test_the_report_has_the_shape_of_the_contract(ledger):
    fixture = Path(__file__).parent / "fixtures" / "contract" / "done.json"
    contract = json.loads(fixture.read_text())["report"]
    report, _ = checked(
        ledger,
        [quote()],
        short_answer=[claim()],
        disagreements=[{"topic": "T", "positions": [position("A"), position("B")]}],
    )

    assert report.keys() == contract.keys()
    assert report["sources"][0].keys() == contract["sources"][0].keys()
    assert items_of(report)[0].keys() == contract["findings"][0]["items"][0].keys()
    assert report["stats"].keys() == contract["stats"].keys()


def test_the_source_names_the_version_that_was_quoted(ledger):
    report, _ = checked(
        ledger,
        [claim(refs=["Berakhot 2a:2"]), quote("Until midnight", "Berakhot 2a:2")],
    )

    assert report["sources"][0]["version"] == "Example translation"


def test_a_published_translation_is_named(ledger):
    report, _ = checked(ledger, [quote(translation="Until the first watch ends.")])

    assert items_of(report)[0]["translated_by"] == "Example translation"


def test_a_ref_that_was_not_opened_is_removed_and_so_is_a_claim_without_one(ledger):
    report, problems = checked(
        ledger,
        [claim("Kept.", ["Berakhot 2a", "Berakhot 9b"]), claim("Gone.", ["Berakhot 9b"])],
    )

    assert [i["text"] for i in items_of(report)] == ["Kept."]
    assert items_of(report)[0]["refs"] == ["Berakhot 2a"]
    assert len(problems) == 2
    assert all("Berakhot 9b" in p or "Gone." in p for p in problems)


def test_a_failed_quote_takes_the_claims_that_rest_only_on_it(ledger):
    report, problems = checked(
        ledger,
        [
            quote("words that are not there", "Berakhot 2a:2"),
            claim("On the same segment.", ["Berakhot 2a:2"]),
            claim("On the whole passage.", ["Berakhot 2a"]),
            claim("Also on another.", ["Berakhot 2a:2", "Genesis 1:1"]),
            claim("Elsewhere.", ["Berakhot 2a:3"]),
        ],
        short_answer=[claim("A summary of it.", ["Berakhot 2a:2"], kind="synthesis")],
        disagreements=[
            {
                "topic": "T",
                "positions": [position("A", ["Berakhot 2a:2"]), position("B", ["Genesis 1:1"])],
            }
        ],
    )

    assert [i["text"] for i in items_of(report)] == ["Also on another.", "Elsewhere."]
    assert report["short_answer"] == []
    assert report["disagreements"] == []
    assert any("word for word" in p for p in problems)


def test_a_quote_that_passed_still_supports_its_ref(ledger):
    report, _ = checked(
        ledger,
        [quote(), quote("not in the text"), claim(refs=["Berakhot 2a:1"])],
    )

    assert [i["kind"] for i in items_of(report)] == ["quote", "claim"]


@pytest.mark.parametrize(
    "text,ref",
    [
        (MIDNIGHT, "Berakhot 2a:3"),  # in the passage, but not in that segment
        (MIDNIGHT, "Exodus 1:1"),  # never opened
        ('<i class="footnote">A note</i>', "Berakhot 2a:3"),
        ("...", "Berakhot 2a"),
    ],
)
def test_bad_quotes(ledger, text, ref):
    report, problems = checked(ledger, [quote(text, ref)])

    assert report["findings"] == []
    assert report["sources"] == []
    assert problems


def test_quoted_words_inside_a_claim_are_checked_too(ledger):
    report, problems = checked(
        ledger,
        [
            claim('The Sages say "Until midnight" and no more.'),
            claim('He says "the evening Shema is never recited" there.'),
            claim("הוא אומר «קורין את שמע בערבין» שם."),
        ],
    )

    assert len(items_of(report)) == 2
    assert any("never recited" in p for p in problems)


def test_a_disagreement_needs_two_positions_with_refs(ledger):
    topic = {"topic": "T", "positions": [position("A"), position("B", [])]}

    report, problems = checked(ledger, disagreements=[topic])

    assert report["disagreements"] == []
    assert problems


def test_not_found_entries_speak_of_these_searches(ledger):
    report, problems = checked(
        ledger, not_found=["An earlier source.", "Nothing on dawn in these searches."]
    )

    assert report["not_found"] == [
        "Not found in these searches: An earlier source.",
        "Nothing on dawn in these searches.",
    ]
    assert problems == []


def test_html_from_the_model_is_dropped(ledger):
    report, _ = checked(ledger, [claim('See <a href="https://evil.example">here</a>.')])

    assert items_of(report)[0]["text"] == "See here."


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {"title": "T"},
        data(sources=[]),
        data(url="https://example.org"),
        data(title=""),
        data([{"kind": "opinion", "text": "x", "refs": []}]),
        data([{"kind": "claim", "text": "x"}]),
        data([{"kind": "claim", "text": "x", "refs": "Berakhot 2a"}]),
        data([{"kind": "claim", "text": "x", "refs": [1]}]),
        data([claim("x" * 5000)]),
        data([{**claim(), "url": "https://example.org"}]),
        data([claim()] * 100),
        data(not_found=[{"text": "x"}]),
        data(disagreements=[{"topic": "T", "positions": [{"holder": "A"}]}]),
    ],
)
def test_the_parser_is_strict(bad):
    with pytest.raises(ReportError):
        parse(bad)


def test_partial_keeps_only_checked_findings(ledger):
    findings = [
        parse_finding({"heading": "Kept", "items": [quote(), quote("invented words")]}),
        Finding("Gone", [Claim("No source.", ["Berakhot 9b"])]),
    ]

    report = partial(ledger, findings, "limit").to_dict()

    assert report["partial"] is True
    assert report["partial_reason"] == "limit"
    assert report["title"] == ledger.run.question
    assert [f["heading"] for f in report["findings"]] == ["Kept"]
    assert [s["ref"] for s in report["sources"]] == ["Berakhot 2a:1"]
    assert report["short_answer"] == []


def test_partial_without_findings_lists_what_was_opened(ledger):
    report = partial(ledger, [], "stopped").to_dict()

    assert report["findings"] == []
    assert [s["ref"] for s in report["sources"]] == ["Berakhot 2a", "Genesis 1:1"]
    assert report["stats"]["sources"] == 2


def test_links_from_refs():
    base = "https://www.sefaria.org"

    assert ref_url(base, "Mishnah Berakhot 1:1") == f"{base}/Mishnah_Berakhot.1.1"
    assert ref_url(base, "Genesis 1:31-2:2") == f"{base}/Genesis.1.31-2.2"
    assert ref_url(base, "Ra'avad (x) 3") == f"{base}/Ra%27avad_%28x%29.3"


def test_markdown_for_history(ledger):
    report = check(
        parse(
            data(
                [quote(translation="At what hour?"), claim(kind="synthesis")],
                short_answer=[claim()],
                disagreements=[{"topic": "T", "positions": [position("A"), position("B")]}],
                not_found=["An earlier source."],
            )
        ),
        ledger,
    ).report

    text = to_markdown(report)

    for expected in (
        "# The evening Shema",
        "## Short answer",
        "## The Mishnah",
        f"> {HEBREW}",
        "Translation by the assistant",
        "The assistant's synthesis",
        "## Disagreements",
        "## Not found in these searches",
        "## Sources",
        "[Berakhot 2a:1](https://www.sefaria.org/Berakhot.2a.1)",
    ):
        assert expected in text


def test_markdown_speaks_the_language_of_the_report(ledger):
    ledger.run.language = "he"
    report = partial(ledger, [Finding("המשנה", [Quote(HEBREW, "Berakhot 2a:1")])], "failed")

    text = to_markdown(report)

    assert "## מקורות" in text
    assert "דוח חלקי" in text
    assert "[ברכות ב׳ א](https://www.sefaria.org/Berakhot.2a.1)" in text


def test_markdown_escapes_what_the_model_wrote(ledger):
    text = "# not a heading [x](javascript:alert(1)) <img src=x> *b* www.evil.example a@b.example"
    report = check(parse(data(title=text, not_found=["1. one in these searches"])), ledger).report
    report.not_found.append("https://evil.example\n## heading in these searches")

    markdown = to_markdown(report)

    assert not re.search(r"(?<!\\)\]\(javascript", markdown)
    assert "<img" not in markdown
    assert "www.evil" not in markdown
    assert "https://" not in markdown
    assert not re.search(r"^## heading", markdown, re.M)
    assert "- 1\\. one" in markdown


# --- What can be corrected, and how ---

ARAMAIC = "tanna heikha kai"


def submitted(ledger, items=(), **extra):
    report = parse(data(items, **extra))
    return report, check(report, ledger)


def test_each_problem_carries_the_id_to_correct_it_by(ledger):
    _, result = submitted(
        ledger,
        [claim("Kept."), quote("words that are not there", "Genesis 1:1")],
        disagreements=[
            {"topic": "T", "positions": [position("A"), position("B", ["Berakhot 9b"])]}
        ],
    )

    assert result.correctable == {"findings[0].items[1]", "disagreements[0].positions[1]"}
    assert {p.split(": ", 1)[0] for p in result.problems} == result.correctable | {
        "disagreements[0]"
    }


def test_a_quote_from_a_ref_not_opened_says_so(ledger):
    _, result = submitted(ledger, [quote(MIDNIGHT, "Exodus 1:1")])

    assert "Exodus 1:1 was not opened" in result.problems[0]
    assert "abbreviations" not in result.problems[0]


def test_a_quote_not_in_an_opened_ref_says_to_copy_it_exactly(ledger):
    _, result = submitted(ledger, [quote("words that are not there", "Berakhot 2a:2")])

    assert "not word for word in Berakhot 2a:2" in result.problems[0]
    assert "abbreviations and prefixes included" in result.problems[0]


def test_the_short_answer_is_offered_for_correction_when_something_is_removed(ledger):
    _, result = submitted(
        ledger,
        [quote("words that are not there", "Berakhot 2a:2")],
        short_answer=[claim("A holds this, B holds that.", ["Genesis 1:1"])],
    )

    assert "short_answer[0]" in result.correctable
    assert result.report.short_answer  # kept unless the model changes it


def test_a_sound_short_answer_is_left_alone_when_nothing_is_removed(ledger):
    _, result = submitted(
        ledger, [claim(refs=["Berakhot 2a", "Berakhot 9b"])], short_answer=[claim()]
    )

    assert result.correctable == {"findings[0].items[0]"}


def test_a_corrected_quote_brings_back_what_rested_on_it(ledger):
    report, result = submitted(
        ledger,
        [quote("words that are not there", "Berakhot 2a:2"), claim("On it.", ["Berakhot 2a:2"])],
    )

    fixed = correct(
        report, [{"id": "findings[0].items[0]", "text": "Until midnight"}], result.correctable
    )
    after = check(fixed, ledger).report.to_dict()

    assert [i["kind"] for i in items_of(after)] == ["quote", "claim"]
    assert report.findings[0].items[0].text == "words that are not there"  # not changed


@pytest.mark.parametrize(
    "correction",
    [
        {"id": "findings[0].items[1]", "text": "Changed."},  # a valid item: not listed
        {"id": "findings[0].items[7]", "text": "New."},
        {"id": ["findings[0].items[0]"], "text": "x"},
        {"id": "findings[0].items[0]", "url": "https://example.org"},
        {"id": "findings[0].items[0]", "text": ""},
        "findings[0].items[0]",
    ],
)
def test_a_correction_that_is_not_listed_or_not_well_formed_changes_nothing(ledger, correction):
    report, result = submitted(
        ledger,
        [quote("words that are not there", "Berakhot 2a:2"), claim("Kept.", ["Genesis 1:1"])],
    )

    assert correct(report, [correction], result.correctable) == report


def test_positions_and_the_short_answer_are_corrected_by_their_ids(ledger):
    refs = ["Genesis 1:1"]
    report, result = submitted(
        ledger,
        [quote("words that are not there", "Berakhot 2a:2")],
        short_answer=[claim("Old.", refs)],
        disagreements=[
            {"topic": "T", "positions": [position("A", refs), position("B", ["Berakhot 9b"])]}
        ],
    )

    fixed = correct(
        report,
        [
            {"id": "short_answer[0]", "text": "New."},
            {"id": "disagreements[0].positions[1]", "refs": refs},
        ],
        result.correctable,
    )
    after = check(fixed, ledger).report

    assert [i.text for i in after.short_answer] == ["New."]
    assert [p.holder for p in after.disagreements[0].positions] == ["A", "B"]


# --- Translations ---

COPY = "מאימתי קורין את שמע בלילה"
DIFFERENT = "מאיזו שעה מתחיל זמן קריאתה"


def translation_of(ledger, text, language="he", source=HEBREW):
    ledger.run.language = language
    report, _ = checked(ledger, [quote(source, translation=text)])
    item = items_of(report)[0]
    return item["translation"], item["translated_by"]


@pytest.mark.parametrize("copy", [COPY, HEBREW])
def test_a_hebrew_report_drops_a_translation_that_repeats_the_hebrew(ledger, copy):
    assert translation_of(ledger, copy) == ("", "")


def test_a_hebrew_report_keeps_a_translation_in_other_words(ledger):
    assert translation_of(ledger, DIFFERENT) == (DIFFERENT, "assistant")


def test_an_english_report_keeps_its_translations(ledger):
    assert translation_of(ledger, COPY, "en") == (COPY, "assistant")


def test_a_hebrew_report_keeps_the_translation_of_an_english_quote(ledger):
    words = "Until midnight"
    ledger.run.language = "he"
    report, _ = checked(ledger, [quote(words, "Berakhot 2a:2", translation=words + " exactly")])

    assert items_of(report)[0]["translated_by"] == "assistant"


# --- Near matches ---

GEMARA = "אמר רבי יוחנן כל השומר שבת כהלכתה אין מוחלין לו על עונותיו אלא בתשובה גמורה"
NEARLY = GEMARA.replace("עונותיו", "עוונותיו")


def save(ledger, ref, *versions):
    ledger.save(
        Passage(
            ref,
            ref,
            [Version(title, "he", "rtl", [Segment(f"{ref}:1", text)]) for title, text in versions],
            1,
        )
    )


def test_a_near_quote_takes_the_sources_words_and_keeps_what_rests_on_it(ledger, caplog):
    save(ledger, "Shabbat 118b", ("Other", "אין כאן דבר"), ("Vilna", GEMARA))
    logging.getLogger("chat").addHandler(caplog.handler)

    with caplog.at_level(logging.INFO, logger="chat.research"):
        _, result = submitted(
            ledger,
            [
                quote(NEARLY, "Shabbat 118b", translation="Whoever keeps Shabbat."),
                claim("On it.", ["Shabbat 118b"]),
            ],
            short_answer=[claim("From it.", ["Shabbat 118b"])],
        )
    logging.getLogger("chat").removeHandler(caplog.handler)
    report = result.report.to_dict()

    assert result.problems == [] and result.correctable == set()
    assert items_of(report)[0] == {
        "kind": "quote",
        "text": GEMARA,
        "ref": "Shabbat 118b",
        "translation": "Whoever keeps Shabbat.",
        "translated_by": "assistant",
    }
    assert [i["kind"] for i in items_of(report)] == ["quote", "claim"]
    assert report["short_answer"]
    assert [s["version"] for s in report["sources"]] == ["Vilna"]
    assert "research quotes replaced: 1" in caplog.text
    assert "Shabbat" not in caplog.text and "שבת" not in caplog.text


def test_only_the_cited_ref_is_searched(ledger):
    save(ledger, "Shabbat 118b", ("Vilna", GEMARA))

    report, problems = checked(ledger, [quote(NEARLY, "Berakhot 2a:1")])

    assert report["findings"] == []
    assert problems


def test_a_near_quote_inside_a_claims_prose_is_still_removed(ledger):
    save(ledger, "Shabbat 118b", ("Vilna", GEMARA))

    report, problems = checked(
        ledger, [quote(NEARLY, "Shabbat 118b"), claim(f'He says "{NEARLY}".', ["Shabbat 118b"])]
    )

    assert [i["kind"] for i in items_of(report)] == ["quote"]
    assert "not word for word" in problems[0]


def test_a_hebrew_restatement_of_a_replaced_quote_is_dropped(ledger):
    save(ledger, "Shabbat 118b", ("Vilna", GEMARA))
    ledger.run.language = "he"

    report, _ = checked(ledger, [quote(NEARLY, "Shabbat 118b", translation=NEARLY)])

    assert items_of(report)[0]["text"] == GEMARA
    assert items_of(report)[0]["translation"] == ""


def test_a_corrected_quote_that_is_nearly_right_is_replaced_too(ledger):
    save(ledger, "Shabbat 118b", ("Vilna", GEMARA))
    report, result = submitted(ledger, [quote("words that are not there", "Shabbat 118b")])

    fixed = correct(report, [{"id": "findings[0].items[0]", "text": NEARLY}], result.correctable)

    assert items_of(check(fixed, ledger).report.to_dict())[0]["text"] == GEMARA
