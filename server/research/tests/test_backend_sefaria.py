"""The Sefaria search backend: what it asks for, and what it hands on."""

from unittest.mock import AsyncMock

import pytest

from research.backends.base import DATA_NOTICE, NotFound, render
from research.backends.sefaria import SefariaBackend
from research.quotes import plain_text
from research.tests.sefaria_fixtures import BASE_URL, backend, fixture


async def test_read_asks_for_the_source_and_a_translation():
    search, requests = backend()
    passage = await search.read("Genesis 1:1")

    assert requests == [("api/v3/texts/Genesis%201%3A1", {"version": ["source", "translation"]})]
    assert (passage.ref, passage.he_ref) == ("Genesis 1:1", "בראשית א׳:א׳")
    source, translation = passage.versions
    assert (source.version_title, source.language, source.direction) == (
        "Miqra according to the Masorah",
        "he",
        "rtl",
    )
    assert (translation.language, translation.direction) == ("en", "ltr")
    assert translation.segments[0].ref == "Genesis 1:1"
    assert translation.text == "In the beginning heaven and earth were made."
    assert "<" not in source.text
    assert not passage.cut


async def test_a_section_gives_each_segment_its_ref():
    search, _ = backend()
    passage = await search.read("Berakhot 2a")

    assert [s.ref for s in passage.versions[0].segments] == [
        "Berakhot 2a:1",
        "Berakhot 2a:2",
        "Berakhot 2a:3",
    ]
    assert passage.versions[1].segments[2].text == "Rabban Gamliel says: Until dawn."


async def test_a_nested_passage_gives_each_segment_its_ref():
    search, _ = backend()
    passage = await search.read("Genesis 1:31-2:2")

    assert [s.ref for s in passage.versions[0].segments] == [
        "Genesis 1:31",
        "Genesis 2:1",
        "Genesis 2:2",
    ]


async def test_a_range_and_a_deeper_section():
    version = {"versionTitle": "Example", "actualLanguage": "en", "direction": "ltr"}
    search, _ = backend(
        {
            "api/v3/texts/Genesis 1:3-4": {
                "ref": "Genesis 1:3-4",
                "textDepth": 2,
                "versions": [{**version, "text": ["a", "b"]}],
            },
            "api/v3/texts/Rashi on Genesis 1": {
                "ref": "Rashi on Genesis 1",
                "textDepth": 3,
                "versions": [{**version, "text": [["a", "b"], [], ["c"]]}],
            },
        }
    )

    verses = await search.read("Genesis 1:3-4")
    comments = await search.read("Rashi on Genesis 1")

    assert [s.ref for s in verses.versions[0].segments] == ["Genesis 1:3", "Genesis 1:4"]
    assert [s.ref for s in comments.versions[0].segments] == [
        "Rashi on Genesis 1:1:1",
        "Rashi on Genesis 1:1:2",
        "Rashi on Genesis 1:3:1",
    ]


async def test_a_long_passage_is_cut_between_segments_and_says_so(monkeypatch):
    monkeypatch.setattr("research.backends.sefaria.MAX_PASSAGE_CHARS", 300)
    search, _ = backend()
    passage = await search.read("Berakhot 2a")

    assert passage.cut
    assert [len(v.segments) for v in passage.versions] == [1, 1]
    whole = fixture("section")["versions"][0]["text"][0]
    assert passage.versions[0].segments[0].text == plain_text(whole)
    assert ", 1 of 3 segments. To see the rest" in render(passage)


@pytest.mark.parametrize(
    "answers",
    [
        None,
        {"api/v3/texts/Nowhere 1": {"error": "no such ref"}},
        {"api/v3/texts/Nowhere 1": {"ref": "Nowhere 1", "versions": []}},
        {"api/v3/texts/Nowhere 1": {"ref": "Nowhere 1", "versions": [{"text": []}]}},
    ],
)
async def test_a_ref_without_text_is_not_found(answers):
    search, _ = backend(answers)
    with pytest.raises(NotFound):
        await search.read("Nowhere 1")


async def test_a_rendered_passage_says_it_is_data():
    search, _ = backend()
    text = render(await search.read("Berakhot 2a"))

    assert text.startswith(DATA_NOTICE)
    assert "[Berakhot 2a:2] And the Sages say: Until midnight." in text
    assert "Example translation" in text
    assert "A note with" not in text


async def test_find_searches_the_library_or_one_book():
    search, _ = backend()
    hit = {"ref": "Genesis 1:1", "text_snippet": "<b>In</b> the beginning", "categories": []}
    search.client.text_search = AsyncMock(return_value=[hit, {**hit, "text_snippet": "other"}])
    search.client.search_in_book = AsyncMock(return_value={"no_results": True})

    hits = await search.find("beginning")
    none = await search.find("beginning", book="Exodus")

    assert [(h.ref, h.snippet) for h in hits] == [("Genesis 1:1", "In the beginning")]
    assert none == []
    search.client.search_in_book.assert_awaited_once_with("beginning", "Exodus", 10)
    assert render(hits).startswith(DATA_NOTICE)
    assert render(none).startswith(DATA_NOTICE)


async def test_links_and_resolve():
    search, _ = backend(
        {
            "api/links/Genesis 1:1": [
                {"sourceRef": "Rashi on Genesis 1:1:1", "category": "Commentary", "type": "c"}
            ],
            "api/ref/Genesis 1:1": {
                "is_ref": True,
                "normalized": "Genesis 1:1",
                "hebrew": "בראשית א׳:א׳",
                "url_ref": "Genesis.1.1",
            },
            "api/ref/Nowhere": {"is_ref": False},
        }
    )

    links = await search.links("Genesis 1:1")
    resolved = await search.resolve("Genesis 1:1")

    assert [(link.ref, link.category) for link in links] == [
        ("Rashi on Genesis 1:1:1", "Commentary")
    ]
    assert render(links).startswith(DATA_NOTICE)
    assert (resolved.ref, resolved.he_ref, resolved.url) == (
        "Genesis 1:1",
        "בראשית א׳:א׳",
        f"{BASE_URL}/Genesis.1.1",
    )
    assert await search.resolve("Nowhere") is None


async def test_browse_the_top_a_category_and_a_book():
    search, _ = backend()
    search.client.get_library_index = AsyncMock(
        return_value=[
            {
                "category": "Tanakh",
                "heCategory": "תנ״ך",
                "contents": [{"title": "Genesis", "heTitle": "בראשית"}],
            }
        ]
    )
    search.catalog.cache_ttl_seconds = 0  # the catalog is cached for the whole process

    top = await search.browse()
    tanakh = await search.browse("Tanakh")
    book = await search.browse("Genesis")
    nothing = await search.browse("zzzz")

    assert [entry.title for entry in top.entries] == ["Tanakh"]
    assert (tanakh.title, tanakh.he_title) == ("Tanakh", "תנ״ך")
    assert [(e.path, e.he_title) for e in tanakh.entries] == [("Tanakh/Genesis", "בראשית")]
    assert (book.title, book.he_title, book.entries, book.is_book) == (
        "Genesis",
        "בראשית",
        [],
        True,
    )
    assert "This is a book" in render(book)
    assert nothing.entries == []
    assert render(tanakh).startswith(DATA_NOTICE)


def test_the_client_uses_the_base_url_of_the_run():
    search = SefariaBackend(base_url="https://www.sefaria.org.il")
    assert search.client.base_url == "https://www.sefaria.org.il"


def test_fixtures_are_the_v3_shape():
    assert isinstance(fixture("segment")["versions"][0]["text"], str)
    assert isinstance(fixture("spanning")["versions"][0]["text"][0], list)
