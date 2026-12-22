"""The source ledger: every opened passage in full, and where a cited ref is in it."""

import pytest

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
    from asgiref.sync import async_to_sync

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


def test_links_use_the_sefaria_of_the_run():
    assert Ledger(make_run()).base_url == "https://www.sefaria.org"
    run = make_run(sefaria_base_url="https://www.sefaria.org.il/")
    assert Ledger(run).base_url == "https://www.sefaria.org.il"
