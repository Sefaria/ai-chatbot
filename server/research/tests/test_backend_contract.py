"""The same behaviour from both search backends, the Sefaria API and the PageIndex service."""

import pytest

from research.backends.base import DATA_NOTICE, NotFound, render
from research.backends.pageindex import PageIndexBackend
from research.ledger import Ledger
from research.quotes import found
from research.tests.helpers import make_run
from research.tests.pageindex_fixtures import TOKEN, service
from research.tests.sefaria_fixtures import BASE_URL, backend

GENESIS_HE = "בראשית א׳:א׳"
SEFARIA_ANSWERS = {
    "api/links/Genesis 1:1": [
        {"sourceRef": "Rashi on Genesis 1:1:1", "category": "Commentary", "type": "commentary"}
    ],
    "api/ref/Genesis 1:1": {
        "is_ref": True,
        "normalized": "Genesis 1:1",
        "hebrew": GENESIS_HE,
        "url_ref": "Genesis.1.1",
    },
    "api/ref/Nowhere 1": {"is_ref": False},
}
SEFARIA_INDEX = [
    {
        "category": "Tanakh",
        "heCategory": "תנ״ך",
        "contents": [{"title": "Genesis", "heTitle": "בראשית"}],
    }
]


def sefaria():
    search, _ = backend(SEFARIA_ANSWERS)

    async def text_search(query, filters=None, size=10):
        if query == "zzzz qqqq":
            return []
        return [{"ref": "Berakhot 2a:1", "text_snippet": "<b>From when</b>"}]

    async def library_index():
        return SEFARIA_INDEX

    search.client.text_search = text_search
    search.client.get_library_index = library_index
    search.catalog.cache_ttl_seconds = 0  # the catalog is cached for the whole process
    return search


@pytest.fixture(scope="module")
def pageindex():
    with service() as fake:
        yield fake


@pytest.fixture(params=["sefaria", "pageindex"])
async def search(request):
    if request.param == "sefaria":
        yield sefaria()
        return
    fake = request.getfixturevalue("pageindex")
    found_backend = PageIndexBackend(url=fake.url, token=TOKEN, base_url=BASE_URL)
    yield found_backend
    await found_backend.close()


async def test_read_gives_the_original_and_a_translation(search):
    passage = await search.read("Genesis 1:1")

    assert (passage.ref, passage.he_ref) == ("Genesis 1:1", GENESIS_HE)
    source, translation = passage.versions
    assert (source.language, source.direction) == ("he", "rtl")
    assert (translation.language, translation.direction) == ("en", "ltr")
    assert [s.ref for s in source.segments] == ["Genesis 1:1"]
    assert found("בראשית ברא אלהים", source.text)
    assert "beginning" in translation.text.lower() or "began" in translation.text.lower()
    assert not passage.cut


@pytest.mark.parametrize(
    "ref,segments",
    [
        ("Berakhot 2a", ["Berakhot 2a:1", "Berakhot 2a:2", "Berakhot 2a:3"]),
        ("Genesis 1:31-2:2", ["Genesis 1:31", "Genesis 2:1", "Genesis 2:2"]),
    ],
)
async def test_read_names_each_segment(search, ref, segments):
    passage = await search.read(ref)

    for version in passage.versions:
        assert [s.ref for s in version.segments][: len(segments)] == segments
        assert all(s.text and "<" not in s.text and "###" not in s.text for s in version.segments)


@pytest.mark.parametrize("ref", ["Nowhere 1", "Berakhot 999a"])
async def test_an_unknown_ref_is_not_found(search, ref):
    with pytest.raises(NotFound):
        await search.read(ref)


async def test_a_long_passage_is_cut_between_segments_and_says_so(search, monkeypatch):
    for module in ("sefaria", "pageindex"):
        monkeypatch.setattr(f"research.backends.{module}.MAX_PASSAGE_CHARS", 300)
    passage = await search.read("Berakhot 2a")

    assert passage.cut
    assert [len(v.segments) for v in passage.versions] == [1, 1]
    assert "segments. To see the rest" in render(passage)
    assert "read the refs after that one" in render(passage)


async def test_a_rendered_passage_says_it_is_data(search):
    text = render(await search.read("Berakhot 2a"))

    assert text.startswith(DATA_NOTICE)
    assert "Ref: Berakhot 2a (ברכות ב׳ א)" in text
    assert "[Berakhot 2a:2] " in text
    assert "[he, rtl]" in text and "[en, ltr]" in text


async def test_find(search):
    hits = await search.find("evening Shema")
    nothing = await search.find("zzzz qqqq")

    assert any(h.ref.startswith("Berakhot") for h in hits)
    assert all(h.ref and h.snippet and "<" not in h.snippet for h in hits)
    assert not any(h.ref.startswith(("work:", "scope:", "cat:")) for h in hits)
    assert len(hits) <= 10
    assert nothing == []
    assert render(nothing).startswith(DATA_NOTICE)


async def test_links(search):
    links = await search.links("Genesis 1:1")

    assert links and len(links) <= 60
    assert len({link.ref for link in links}) == len(links)
    assert all(link.ref and link.category for link in links)
    assert any("Commentary" in f"{link.category}".title() for link in links)
    assert render(links).startswith(DATA_NOTICE)


async def test_resolve(search):
    resolved = await search.resolve("Genesis 1:1")

    assert (resolved.ref, resolved.he_ref, resolved.url) == (
        "Genesis 1:1",
        GENESIS_HE,
        f"{BASE_URL}/Genesis.1.1",
    )
    assert await search.resolve("Nowhere 1") is None


async def test_browse_the_top_a_category_and_a_book(search):
    top = await search.browse()
    tanakh = await search.browse("Tanakh")
    book = await search.browse("Genesis")

    assert "Tanakh" in [entry.path for entry in top.entries]
    assert tanakh.title == "Tanakh" and tanakh.he_title
    assert any("Genesis" in e.path or "Torah" in e.path for e in tanakh.entries)
    assert book.title == "Genesis" and book.is_book
    assert render(book).startswith(DATA_NOTICE)


@pytest.mark.django_db(transaction=True)
async def test_what_was_read_bears_out_quotes(search):
    from asgiref.sync import sync_to_async

    passage = await search.read("Berakhot 2a")

    def check():
        from django.db import connection

        ledger = Ledger(make_run())
        ledger.save(passage)
        segment = ledger.find("Berakhot 2a:1")
        assert segment.he_ref == "ברכות ב׳ א:א׳"
        assert any(found("מאימתי קורין את שמע בערבין", v.text) for v in segment.versions)
        assert ledger.find("Berakhot 2a:1-2")
        assert ledger.find("ברכות ב׳ א")
        connection.close()  # this thread's own

    await sync_to_async(check)()


async def test_links_carry_a_hebrew_name_only_where_the_answer_has_one():
    search, _ = backend(
        {
            "api/links/Genesis 1:1": [
                {"sourceRef": "Rashi on Genesis 1:1:1", "sourceHeRef": "רש״י על בראשית א׳:א׳:א׳"},
                {"sourceRef": "Ramban on Genesis 1:1:1"},
            ]
        }
    )

    links = await search.links("Genesis 1:1")

    assert [(link.ref, link.he_ref) for link in links] == [
        ("Rashi on Genesis 1:1:1", "רש״י על בראשית א׳:א׳:א׳"),
        ("Ramban on Genesis 1:1:1", ""),
    ]
    assert "רש״י" not in render(links)


async def test_pageindex_search_keeps_the_hebrew_name_of_each_hit(pageindex):
    search = PageIndexBackend(url=pageindex.url, token=TOKEN, base_url=BASE_URL)
    try:
        hits = await search.find("evening Shema")
    finally:
        await search.close()

    named = {hit.ref: hit.he_ref for hit in hits}
    assert named["Jerusalem Talmud Berakhot 1:1"] == "תלמוד ירושלמי ברכות א׳:א׳"
    assert all(named.values())
    assert not any(he in render(hits) for he in named.values())
