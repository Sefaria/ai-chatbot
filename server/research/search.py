"""
Sefaria's own tools for research (search by meaning, topic pages, dictionaries), and the
merging of several searches into one list.

Every answer is kept short: a run makes many calls, and they all stay in the model's context.
"""

import asyncio
import logging
import re
from dataclasses import dataclass, replace
from urllib.parse import quote

import httpx

from chat.V2.agent.sefaria_client import SefariaClient

from .backends.base import DATA_NOTICE, Hit
from .ledger import ref_key
from .quotes import plain_text

logger = logging.getLogger("chat.research")

SEARCH_SECONDS = 8  # of one search, when another is there to answer
CLIENT_SECONDS = 15  # of one request
RRF_K = 60
MAX_FOUND = 15  # places in one answer
MAX_SNIPPET_CHARS = 200
MAX_TOPIC_REFS = 15
MAX_DESCRIPTION_CHARS = 600
MAX_ENTRIES = 8  # of the dictionaries
MAX_ENTRY_CHARS = 300
MAX_SUGGESTIONS = 5  # of names, for a ref that is not one

_MARKDOWN_LINK = re.compile(r"\[([^\]]*)\]\((?:[^()]|\([^()]*\))*\)")


@dataclass(frozen=True)
class Topic:
    title: str
    he_title: str
    description: str
    refs: list[str]


@dataclass(frozen=True)
class DictionaryEntry:
    ref: str
    headword: str
    lexicon: str
    text: str


def _short(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " ..."


class SefariaTools:
    """The tools of one run. No connection is made until one is used."""

    def __init__(self, base_url: str = ""):
        """`base_url` is the run's Sefaria."""
        self.base_url = base_url
        self._client: SefariaClient | None = None

    @property
    def client(self) -> SefariaClient:
        if self._client is None:
            self._client = SefariaClient(base_url=self.base_url or None, timeout=CLIENT_SECONDS)
        return self._client

    async def close(self) -> None:
        client, self._client = self._client, None
        if client:
            await client.close()

    async def by_meaning(self, query: str, *, book: str = "") -> list[Hit]:
        # Not the client's semantic_search(): that one always asks for the linked passages
        # too, which the server may spend many seconds gathering. The request goes through
        # the client's connection all the same, so the API key is attached as for chat.
        body = {"query": query, "result_limit": MAX_FOUND, "include_linked_refs": False}
        if book:
            body["filters"] = {"index_title": book}
        http = await self.client._get_client()
        response = await http.post(f"{self.client.base_url}/api/knn-search", json=body)
        response.raise_for_status()
        answer = response.json()
        return [
            Hit(r["ref"], plain_text(r.get("text") or "")) for r in answer["results"] if r["ref"]
        ]

    async def topic(self, words: str, language: str) -> Topic | None:
        # The library's own topics first; any topic, or the words as its address, after that.
        found = await self.client.search_topics(words, limit=1, pool="library")
        found = found or await self.client.search_topics(words, limit=1)
        if not found:
            return None
        data = await self.client._get_json(
            f"api/v2/topics/{quote(found[0]['slug'], safe='')}", {"with_refs": "1"}
        )
        title = data.get("primaryTitle") or {}
        description = data.get("description") or data.get("categoryDescription") or {}
        description = description.get(language) or description.get("en") or ""
        return Topic(
            title.get("en") or found[0]["title"],
            title.get("he") or "",
            _short(_MARKDOWN_LINK.sub(r"\1", description), MAX_DESCRIPTION_CHARS),
            _main_refs(data.get("refs"), language),
        )

    async def suggest(self, name: str) -> list[str]:
        """Names of the library close to one that is not a ref."""
        found = await self.client.clarify_name_argument(name, limit=20, type_filter="ref")
        keys = [
            o["key"]
            for o in found.get("completion_objects", [])
            if o.get("type") == "ref" and isinstance(o.get("key"), str)
        ]
        return list(dict.fromkeys(keys))[:MAX_SUGGESTIONS]

    async def dictionary(self, word: str) -> list[DictionaryEntry]:
        found = await self.client.search_in_dictionaries(word)
        return [
            DictionaryEntry(
                e["ref"],
                e.get("headword") or "",
                e.get("lexicon_name") or "",
                _short(plain_text(e.get("text") or ""), MAX_ENTRY_CHARS),
            )
            for e in found[:MAX_ENTRIES]
            if e.get("ref")
        ]


def _main_refs(groups, language: str) -> list[str]:
    """A topic's central passages: those curated as such first, then the much-cited ones."""
    links = [
        link
        for group in (groups or {}).values()
        for link in group.get("refs", [])
        if link.get("ref") and not link.get("is_sheet")
    ]

    def rank(link):
        order = link.get("order") or {}
        primacy = order.get("curatedPrimacy") or {}
        return (-(primacy.get(language) or 0), -(order.get("pr") or 0))

    return list(dict.fromkeys(link["ref"] for link in sorted(links, key=rank)))[:MAX_TOPIC_REFS]


def merge(searches: list[tuple[str, list[Hit]]]) -> list[tuple[Hit, list[str]]]:
    """One list from several, by reciprocal rank: the scores of two searches do not compare.

    Each place is listed once, with the searches that found it.
    """
    scores: dict[str, float] = {}
    hits: dict[str, Hit] = {}
    found_by: dict[str, list[str]] = {}
    for name, results in searches:
        unique = {}
        for hit in results:
            unique.setdefault(ref_key(hit.ref), hit)
        for rank, (key, hit) in enumerate(unique.items(), start=1):
            scores[key] = scores.get(key, 0) + 1 / (RRF_K + rank)
            found_by.setdefault(key, []).append(name)
            kept = hits.setdefault(key, hit)
            # The library's own words say more than a summary of them.
            if kept.snippet.startswith("(summary)") and not hit.snippet.startswith("(summary)"):
                hits[key] = replace(kept, snippet=hit.snippet)
    best = sorted(scores, key=scores.get, reverse=True)[:MAX_FOUND]  # ties: the first search first
    return [(hits[key], found_by[key]) for key in best]


async def together(searches: dict) -> tuple[list[tuple[str, list[Hit]]], list[str]]:
    """Run {name: coroutine} at once: what each found, and {name: "slow" or "failed"} for those
    that did not answer. When none did, the first one's error is raised, with that as its
    `silent`."""

    async def ask(search):
        # Alone, a search keeps its own patience: there is nothing to show in its place.
        async with asyncio.timeout(SEARCH_SECONDS if len(searches) > 1 else None):
            return await search

    answers = await asyncio.gather(*map(ask, searches.values()), return_exceptions=True)
    found, silent, errors = [], {}, []
    for name, answer in zip(searches, answers, strict=True):
        if isinstance(answer, Exception):
            # The type and status only: messages of HTTP errors hold the query.
            status = getattr(getattr(answer, "response", None), "status_code", "")
            logger.warning("research search=%s error=%s %s", name, type(answer).__name__, status)
            slow = isinstance(answer, TimeoutError | httpx.TimeoutException)
            silent[name] = "slow" if slow else "failed"
            errors.append(answer)
        else:
            found.append((name, answer))
    if not found:
        errors[0].silent = silent
        raise errors[0]
    return found, silent


def render_found(results: list[tuple[Hit, list[str]]], notes: list[str]) -> str:
    lines = [
        f"{hit.ref} [{', '.join(names)}]: {_short(hit.snippet, MAX_SNIPPET_CHARS)}"
        for hit, names in results
    ]
    return "\n".join([DATA_NOTICE, *(lines or ["Nothing found."]), *notes])


def render_topic(topic: Topic) -> str:
    lines = [f"Topic: {topic.title}" + (f" ({topic.he_title})" if topic.he_title else "")]
    if topic.description:
        lines.append(
            f"Description, written about the topic and never to be quoted: {topic.description}"
        )
    lines.append("Main refs to read: " + ("; ".join(topic.refs) or "none listed"))
    return "\n".join([DATA_NOTICE, *lines])


def render_entries(entries: list[DictionaryEntry]) -> str:
    lines = [f"{e.ref} ({e.lexicon}) {e.headword}: {e.text}" for e in entries]
    return "\n".join([DATA_NOTICE, *(lines or ["Nothing found."])])
