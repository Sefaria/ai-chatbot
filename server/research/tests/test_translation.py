"""A Hebrew research reads the source; the translation comes when asked, or where there is no source."""

import pytest
from asgiref.sync import async_to_sync, sync_to_async

from research.agent import ResearchAgent, system_prompt
from research.backends import pageindex
from research.backends.base import render
from research.backends.pageindex import PageIndexBackend
from research.backends.sefaria import SefariaBackend
from research.budget import Budget
from research.ledger import Ledger
from research.quotes import found
from research.tests.helpers import make_run
from research.tests.pageindex_fixtures import TOKEN, service
from research.tests.sefaria_fixtures import BASE_URL, backend
from research.tests.test_backend_pageindex import segment_answer

LINE = "published translation, not given here"
# The second segment has no source, the third no translation.
MIXED = "### Odd 1:1\n\nאחד\n\nOne.\n\n### Odd 1:2\n\nTwo only.\n\n### Odd 1:3\n\nשלוש"
ENGLISH = "### Only 1:1\n\nOne.\n\n### Only 1:2\n\nTwo."
# A translation much longer than its source.
LONG = "".join(f"### Long 1:{n}\n\nשלום שלום\n\n{'word ' * 40}\n\n" for n in range(1, 7))


def answers(fake):
    for ref, text in (("Odd 1", MIXED), ("Only 1", ENGLISH), ("Long 1", LONG)):
        fake.answer("get_content", {"ref": ref}, segment_answer(ref, text))


@pytest.fixture(scope="module")
def fake():
    with service() as running:
        answers(running)
        yield running


def client(fake):
    return PageIndexBackend(url=fake.url, token=TOKEN, base_url=BASE_URL)


@pytest.fixture
async def search(fake):
    made = client(fake)
    yield made
    await made.close()


def given(passage):
    return {v.language: [s.text for s in v.segments] for v in passage.versions}


async def test_without_the_translation_only_the_source_is_given(search):
    passage = await search.read("Genesis 1:1", translation=False)

    assert [v.language for v in passage.versions] == ["he"]
    assert passage.translation_left_out
    assert LINE in render(passage) and "[en, ltr]" not in render(passage)


async def test_the_sefaria_backend_leaves_the_translation_out_too():
    search, _ = backend()
    passage = await search.read("Berakhot 2a", translation=False)

    assert [v.language for v in passage.versions] == ["he"]
    assert passage.translation_left_out and LINE in render(passage)


async def test_a_segment_with_no_source_comes_in_english(search):
    passage = await search.read("Odd 1", translation=False)

    assert given(passage) == {"he": ["אחד", "", "שלוש"], "en": ["", "Two only.", ""]}
    text = render(passage)
    assert "[Odd 1:2] Two only." in text and "One." not in text
    assert LINE in text


async def test_a_work_only_in_english_is_given_whole(search):
    passage = await search.read("Only 1", translation=False)

    assert given(passage) == {"en": ["One.", "Two."]}
    assert not passage.translation_left_out and LINE not in render(passage)


async def test_the_sefaria_backend_gives_english_where_the_source_is_missing():
    def version(language, text):
        return {"language": language, "direction": "ltr", "versionTitle": language, "text": text}

    data = {
        "ref": "Odd 1",
        "textDepth": 2,
        "versions": [version("he", ["אחד", ""]), version("en", ["One.", "Two."])],
    }
    search, _ = backend({"api/v3/texts/Odd 1": data})
    assert isinstance(search, SefariaBackend)
    passage = await search.read("Odd 1", translation=False)

    assert given(passage) == {"he": ["אחד", ""], "en": ["", "Two."]}


async def test_the_cut_counts_only_what_is_given(search, monkeypatch):
    monkeypatch.setattr(pageindex, "MAX_PASSAGE_CHARS", 500)
    both = await search.read("Long 1")
    alone = await search.read("Long 1", translation=False)

    assert both.cut and len(both.versions[0].segments) == 2
    assert not alone.cut and len(alone.versions[0].segments) == 6


async def test_parts_are_fetched_by_the_size_of_what_is_given(fake, search, monkeypatch):
    monkeypatch.setattr(pageindex, "MAX_PASSAGE_CHARS", 100)
    for part in (1, 2):
        text = f"### Parts 1:{part}\n\nשלום\n\n{'word ' * 40}\n\n"
        args = {"ref": "Parts 1", **({"part": part} if part > 1 else {})}
        fake.answer("get_content", args, segment_answer("Parts 1", text, part=part, parts=2))
    passage = await search.read("Parts 1", translation=False)

    assert not passage.cut
    assert [s.ref for s in passage.versions[0].segments] == ["Parts 1:1", "Parts 1:2"]


# --- The read tool and the ledger ---


def read_tool(language, search=None):
    run = make_run(status="running", language=language)
    tools = ResearchAgent(run, search, None, Budget(run)).tools()
    return run, next(t for t in tools if t.name == "read")


@pytest.mark.django_db
def test_only_a_hebrew_research_is_offered_the_translation():
    _, hebrew = read_tool("he")
    _, english = read_tool("en")

    assert hebrew.schema["properties"]["translation"]["type"] == "boolean"
    assert "quoted" in hebrew.schema["properties"]["translation"]["description"]
    assert "source language" in hebrew.description
    assert "translation" not in english.schema["properties"]


def reads(fake, language, *inputs):
    """What the read tool answered for each input, and the run."""
    search = client(fake)
    run, tool = read_tool(language, search)

    async def work():
        try:
            return [await tool.run(data) for data in inputs]
        finally:
            await search.close()

    replies = async_to_sync(work)()
    assert not any(r.is_error for r in replies), replies
    return run, [r.text for r in replies]


def stored(run):
    return {s.language: s.segments for s in run.sources.all()}


@pytest.mark.django_db(transaction=True)
def test_an_english_research_reads_both(fake):
    run, [text] = reads(fake, "en", {"ref": "Odd 1"})

    assert "One." in text and "אחד" in text and LINE not in text
    assert [t for _, t in stored(run)["en"]] == ["One.", "Two only.", ""]


@pytest.mark.django_db(transaction=True)
def test_the_ledger_holds_what_was_shown_and_a_second_read_adds_the_translation(fake):
    run, [alone] = reads(fake, "he", {"ref": "Odd 1"})

    assert LINE in alone and "One." not in alone
    assert [t for _, t in stored(run)["en"]] == ["", "Two only.", ""]
    assert not any(found("One.", v.text) for v in Ledger(run).find("Odd 1").versions)
    # A segment with no source is opened in English alone.
    assert [v.language for v in Ledger(run).find("Odd 1:2").versions] == ["en"]
    assert [v.language for v in Ledger(run).find("Odd 1:1").versions] == ["he"]


@pytest.mark.django_db(transaction=True)
def test_reading_again_with_and_without_the_translation_loses_nothing(fake):
    run, [_, asked, _] = reads(
        fake,
        "he",
        {"ref": "Odd 1"},
        {"ref": "Odd 1", "translation": True},
        {"ref": "Odd 1", "translation": False},
    )

    assert "One." in asked and LINE not in asked
    assert run.sources.count() == 2
    assert [t for _, t in stored(run)["en"]] == ["One.", "Two only.", ""]
    assert run.sources.get(language="en").text == "One.\nTwo only."


@pytest.mark.django_db(transaction=True)
def test_a_read_that_is_cut_sooner_keeps_the_source_already_shown(fake, monkeypatch):
    monkeypatch.setattr(pageindex, "MAX_PASSAGE_CHARS", 500)
    run, _ = reads(fake, "he", {"ref": "Long 1"}, {"ref": "Long 1", "translation": True})

    assert len(stored(run)["he"]) == 6 and len(stored(run)["en"]) == 2
    assert Ledger(run).find("Long 1:6")


async def test_the_prompt_says_the_source_is_read_and_cited():
    said = " ".join((await sync_to_async(system_prompt)((), "he")).split())

    assert "the source is what is read and cited" in said
    assert "a note holds the source's own words" in said
    assert "the source is what is read and cited" not in system_prompt((), "en")
