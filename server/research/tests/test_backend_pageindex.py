"""The PageIndex backend: its failures, its limits, and where the token goes."""

import json
import logging

import pytest
from django.core.exceptions import ImproperlyConfigured

from research.backends import backend_factory, pageindex
from research.backends.base import BackendError, NotFound, TooBroad, render
from research.backends.pageindex import PageIndexBackend
from research.backends.sefaria import SefariaBackend
from research.tests.pageindex_fixtures import TOKEN, service
from research.tests.sefaria_fixtures import BASE_URL


@pytest.fixture
def fake():
    with service() as fake:
        yield fake


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(pageindex, "RETRY_DELAYS", (0.05, 0.05))


@pytest.fixture
async def search(fake):
    search = PageIndexBackend(url=fake.url, token=TOKEN, base_url=BASE_URL)
    yield search
    await search.close()


def segment_answer(ref, text, **extra):
    return {"he_ref": "x", "scope": "x", "text": text, "ref": ref, **extra}


# --- The token ---


async def test_the_token_is_sent_only_in_the_authorization_header(fake, search, caplog):
    caplog.set_level(logging.DEBUG)
    passage = await search.read("Genesis 1:1")

    assert fake.authorizations and set(fake.authorizations) == {f"Bearer {TOKEN}"}
    assert not any(TOKEN in url for url in fake.urls)
    assert TOKEN not in json.dumps(fake.calls)
    assert TOKEN not in caplog.text
    assert TOKEN not in render(passage)
    assert TOKEN not in repr(search) + repr([vars(c) for c in vars(search)["_idle"]])


async def test_no_log_line_holds_a_query_or_a_ref(fake, search, caplog):
    caplog.set_level(logging.DEBUG)
    await search.read("Genesis 1:1")
    with pytest.raises((NotFound, BackendError)):
        await search.read("Nowhere 1")
    fake.stop()
    with pytest.raises(BackendError):
        await search.read("Genesis 1:1")

    ours = "\n".join(r.getMessage() for r in caplog.records)
    assert "Genesis" not in ours and "Nowhere" not in ours and TOKEN not in ours


async def test_a_wrong_token_is_refused_without_retries(fake):
    search = PageIndexBackend(url=fake.url, token="not-it", base_url=BASE_URL)
    with pytest.raises(BackendError) as caught:
        await search.read("Genesis 1:1")
    await search.close()

    assert "not-it" not in str(caught.value) and fake.url not in str(caught.value)
    assert len(fake.authorizations) <= 2


# --- The service away ---


async def test_a_service_that_is_down_fails_in_bounded_time(fake, search):
    fake.stop()
    with pytest.raises(BackendError):
        await search.read("Genesis 1:1")


async def test_a_restart_in_mid_run_is_survived(fake, search):
    assert await search.resolve("Genesis 1:1")
    fake.stop()
    fake.start()

    assert (await search.read("Genesis 1:1")).ref == "Genesis 1:1"


async def test_a_call_waits_out_a_short_outage(fake, search, monkeypatch):
    import asyncio

    monkeypatch.setattr(pageindex, "RETRY_DELAYS", (0.3, 0.3, 0.3))
    assert await search.resolve("Genesis 1:1")
    fake.stop()
    call = asyncio.create_task(search.read("Genesis 1:1"))
    await asyncio.sleep(0.4)
    fake.start()

    assert (await call).ref == "Genesis 1:1"


async def test_a_call_that_hangs_is_given_up(fake, search, monkeypatch):
    monkeypatch.setattr(pageindex, "CALL_SECONDS", 0.5)
    monkeypatch.setattr(pageindex, "TOTAL_SECONDS", 1.2)
    fake.mode = "hang"
    with pytest.raises(BackendError):
        await search.read("Genesis 1:1")


async def test_a_call_that_fails_or_hangs_takes_no_other_with_it(fake, search, monkeypatch):
    import asyncio
    import time

    monkeypatch.setattr(pageindex, "CALL_SECONDS", 1)
    monkeypatch.setattr(pageindex, "TOTAL_SECONDS", 1)
    started = time.monotonic()
    answers = await asyncio.gather(
        search.resolve("Oversize 1"),
        search.resolve("Hang 1"),
        *[search.read("Genesis 1:1") for _ in range(4)],
        return_exceptions=True,
    )

    assert [type(a).__name__ for a in answers] == ["BackendError"] * 2 + ["Passage"] * 4
    # Read once each: none was cut off and asked again
    assert sum(args.get("ref") == "Genesis 1:1" for _, args in fake.calls) == 4
    assert time.monotonic() - started < 5


async def test_a_call_given_up_from_outside_leaves_the_next_one_a_sound_connection(fake, search):
    import asyncio

    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.5):
            await search.resolve("Hang 1")

    assert (await search.read("Genesis 1:1")).ref == "Genesis 1:1"
    await search.close()
    assert not search._busy and not search._idle


@pytest.fixture
def made(monkeypatch):
    """Every connection the backend makes, with how often it was closed."""
    made = []

    class Counted(pageindex._Connection):
        def __init__(self, *args):
            super().__init__(*args)
            self.closes = 0
            made.append(self)

        async def close(self):
            self.closes += 1
            await super().close()

    monkeypatch.setattr(pageindex, "_Connection", Counted)
    return made


def assert_all_closed_once(search, made):
    assert not search._idle and not search._busy
    assert [c.closes for c in made] == [1] * len(made)
    assert not any(c.client.is_connected() for c in made)


@pytest.mark.parametrize("calls", [1, 6], ids=["one", "more than run at once"])
async def test_close_keeps_no_connection_of_a_call_still_connecting(fake, search, made, calls):
    import asyncio

    running = [asyncio.create_task(search.read("Genesis 1:1")) for _ in range(calls)]
    await asyncio.sleep(0)
    await search.close()
    await asyncio.gather(*running, return_exceptions=True)
    await asyncio.sleep(0.1)

    assert len(made) <= pageindex.CONCURRENT_CALLS
    assert_all_closed_once(search, made)
    # A call made after it works as before
    assert (await search.read("Genesis 1:1")).ref == "Genesis 1:1"
    assert len(search._idle) == 1


async def test_close_keeps_no_connection_of_a_call_in_flight(fake, search, made, monkeypatch):
    import asyncio

    monkeypatch.setattr(pageindex, "CALL_SECONDS", 2)
    fake.answer("resolve_ref", {"query": "Slow 1"}, {"ref": "Slow 1", "he_ref": "x"})
    running = asyncio.create_task(search.resolve("Slow 1"))
    while not fake.calls:
        await asyncio.sleep(0.01)
    await search.close()
    await asyncio.gather(running, return_exceptions=True)
    await search.close()

    assert len(made) == 1
    assert_all_closed_once(search, made)


async def test_no_new_connection_is_made_for_a_retry_after_close(fake, search, made, monkeypatch):
    import asyncio

    monkeypatch.setattr(pageindex, "RETRY_DELAYS", (0.3, 0.3, 0.3))
    fake.stop()
    running = asyncio.create_task(search.read("Genesis 1:1"))
    while not made or not made[0].closes:  # the first attempt has failed
        await asyncio.sleep(0.01)
    await search.close()

    with pytest.raises(BackendError):
        await running
    assert len(made) == 1
    assert_all_closed_once(search, made)


# --- Bad answers ---


@pytest.mark.parametrize("mode", ["oversize", "not_json", "wrong_shape", "tool_error"])
@pytest.mark.parametrize(
    "call",
    [
        lambda s: s.read("Genesis 1:1"),
        lambda s: s.find("evening Shema"),
        lambda s: s.browse("Tanakh"),
        lambda s: s.links("Genesis 1:1"),
        lambda s: s.resolve("Genesis 1:1"),
    ],
    ids=["read", "find", "browse", "links", "resolve"],
)
async def test_a_bad_answer_is_an_error_and_not_library_text(fake, search, mode, call):
    fake.mode = mode
    with pytest.raises(BackendError) as caught:
        await call(search)
    assert "Genesis" not in str(caught.value)


async def test_an_oversized_answer_is_not_asked_for_again(fake, search):
    fake.mode = "oversize"
    with pytest.raises(BackendError):
        await search.read("Genesis 1:1")

    assert len(fake.calls) == 1


async def test_a_whole_work_is_too_broad(fake, search):
    ref = "Shulchan Arukh, Orach Chayim"
    fake.answer(
        "get_content", {"ref": ref}, {"ref": ref, "he_ref": "x", "type": "work", "scopes": []}
    )
    with pytest.raises(TooBroad):
        await search.read(ref)


# --- Text ---


async def test_a_passage_in_parts_is_read_whole(fake, search):
    fake.answer(
        "get_content",
        {"ref": "Long 1"},
        segment_answer("Long 1", "### Long 1:1\n\nאחד\n\nOne. ", part=1, parts=2),
    )
    fake.answer(
        "get_content",
        {"ref": "Long 1", "part": 2},
        segment_answer("Long 1", "Still one.\n\n### Long 1:2\n\nשתים\n\nTwo.", part=2, parts=2),
    )
    passage = await search.read("Long 1")

    assert not passage.cut
    assert [(s.ref, s.text) for s in passage.versions[1].segments] == [
        ("Long 1:1", "One. Still one."),
        ("Long 1:2", "Two."),
    ]


async def test_parts_past_the_size_limit_are_not_fetched(fake, search, monkeypatch):
    monkeypatch.setattr(pageindex, "MAX_PASSAGE_CHARS", 10)
    text = "### Long 1:1\n\nאחד אחד\n\nOne one.\n\n### Long 1:2\n\nשתים"
    fake.answer("get_content", {"ref": "Long 1"}, segment_answer("Long 1", text, part=1, parts=9))
    passage = await search.read("Long 1")

    assert passage.cut and len(fake.calls) == 1
    assert [s.ref for s in passage.versions[0].segments] == ["Long 1:1"]
    assert "only the first 1 segments are shown" in render(passage)


async def test_one_language_and_escaped_lines(fake, search):
    fake.answer(
        "get_content",
        {"ref": "Odd 1"},
        segment_answer("Odd 1", "### Odd 1:1\n\n\\# not a heading\n\n### Odd 1:2\n\nשלום"),
    )
    hebrew, english = sorted((await search.read("Odd 1")).versions, key=lambda v: v.direction)[::-1]

    assert [(s.ref, s.text) for s in hebrew.segments] == [("Odd 1:1", ""), ("Odd 1:2", "שלום")]
    assert [s.text for s in english.segments] == ["# not a heading", ""]


async def test_no_version_title_is_made_up(search):
    passage = await search.read("Genesis 1:1")

    assert [v.version_title for v in passage.versions] == ["", ""]
    assert "Version: not named [he, rtl]" in render(passage)


async def test_browse_goes_down_to_passages_and_finds_where_to_look(search):
    category = await search.browse("Mishnah/Seder Zeraim")
    book = await search.browse("Mishnah Berakhot")
    daf = await search.browse("Berakhot 2a")
    topic = await search.browse("when may one recite the evening Shema")

    assert "Mishnah Berakhot" in [e.path for e in category.entries]
    assert book.entries[0].path == "Mishnah Berakhot 1" and book.entries[0].note
    assert daf.entries[0].path == "Berakhot 2a:1"
    assert any("Berakhot" in e.path for e in topic.entries)
    assert "Mishnah Berakhot 1 (" in render(book)


async def test_a_work_in_several_parts_lists_them_and_they_can_be_browsed(search):
    work = await search.browse("Shulchan Arukh, Orach Chayim")
    part = await search.browse(work.entries[1].path)

    assert len(work.entries) > 1
    assert part.entries and part.entries[0].path.startswith("Shulchan Arukh, Orach Chayim ")


async def test_find_within_a_book_or_a_category(search, fake):
    in_book = await search.find("evening shema time", book="Mishnah Berakhot")
    in_category = await search.find("שבת", book="Talmud/Bavli")
    unknown = await search.find("evening shema", book="No Such Book At All")

    assert all(h.ref.startswith("Mishnah Berakhot") for h in in_book)
    assert in_category and unknown == []


# --- Settings ---


def test_pageindex_is_the_default(settings):
    settings.DEEP_RESEARCH_BACKEND = "pageindex"
    settings.PAGEINDEX_MCP_URL = "http://127.0.0.1:1/mcp"
    made = backend_factory()(BASE_URL)

    assert isinstance(made, PageIndexBackend)


def test_the_sefaria_api_can_be_chosen(settings):
    settings.DEEP_RESEARCH_BACKEND = "sefaria"

    assert isinstance(backend_factory()(BASE_URL), SefariaBackend)


def test_an_unknown_backend_is_an_error(settings):
    settings.DEEP_RESEARCH_BACKEND = "elastic"
    with pytest.raises(ImproperlyConfigured, match="DEEP_RESEARCH_BACKEND"):
        backend_factory()


def test_the_default_setting():
    from django.conf import settings

    assert settings.DEEP_RESEARCH_BACKEND == "pageindex"


async def test_availability(settings, fake):
    settings.DEEP_RESEARCH_BACKEND = "pageindex"
    settings.PAGEINDEX_MCP_URL, settings.PAGEINDEX_TOKEN = "", TOKEN
    assert "PAGEINDEX_MCP_URL" in await backend_factory().check()

    settings.PAGEINDEX_MCP_URL = fake.url
    assert await backend_factory().check() is None

    settings.PAGEINDEX_TOKEN = "not-it"
    why = await backend_factory().check()
    assert "401" in why and "not-it" not in why and fake.url not in why

    settings.PAGEINDEX_TOKEN = TOKEN
    fake.stop()
    why = await backend_factory().check()
    assert why and TOKEN not in why and fake.url not in why


async def test_the_sefaria_backend_is_always_available(settings):
    settings.DEEP_RESEARCH_BACKEND = "sefaria"

    assert await backend_factory().check() is None


async def test_many_links_keep_the_main_commentaries_and_each_kind(search):
    links = await search.links("Genesis 1:1")

    refs = [link.ref for link in links]
    kinds = {link.category.split(",")[0] for link in links}
    assert refs[0].startswith("Rashi on Genesis 1:1")
    assert any(ref.startswith("Ramban on Genesis") for ref in refs)
    assert {"Tanakh", "Talmud", "Midrash", "Halakhah"} <= kinds
