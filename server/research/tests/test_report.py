"""The report: a strict shape, and nothing in it that the ledger does not bear out."""

import json
import re
from pathlib import Path

import pytest
from asgiref.sync import async_to_sync

from research.ledger import Ledger
from research.report import (
    Claim,
    Finding,
    Quote,
    ReportError,
    check,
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
