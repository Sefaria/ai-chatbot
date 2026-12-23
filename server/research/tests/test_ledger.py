"""The source ledger: every opened passage in full, and where a cited ref is in it."""

import asyncio
import logging
import time
from dataclasses import replace

import pytest
from asgiref.sync import async_to_sync

from research.backends.base import NotFound, Passage
from research.category import Categories
from research.ledger import Ledger
from research.models import ResearchRun
from research.tests.helpers import make_run
from research.tests.sefaria_fixtures import backend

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
    assert segment.he_ref == "ברכות ב׳ א"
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
