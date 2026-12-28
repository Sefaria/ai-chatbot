"""The search backend over the Sefaria API, using the chat agent's client and catalog."""

import re
from urllib.parse import quote

import httpx

from chat.V2.agent.catalog_service import CatalogService
from chat.V2.agent.sefaria_client import SefariaClient

from ..category import category_name
from ..quotes import plain_text
from .base import (
    MAX_ENTRIES,
    MAX_LINKS,
    MAX_PASSAGE_CHARS,
    Entry,
    Hit,
    Link,
    Links,
    Listing,
    NotFound,
    Passage,
    Resolved,
    Segment,
    Version,
    by_turns,
    count_works,
    limit_passage,
    of_work,
    source_only,
)

MAX_COMMENTARIES = 20  # of the links shown, when there are more than fit
_ADDRESS = re.compile(r" (\d+[ab]?(?::\d+)*)$")
_RANGE = re.compile(r"^(.* \d+[ab]?(?::\d+)*):(\d+)-\d+$")


def _segments(ref: str, text, depth: int | None, spanning: list[str] | None = None):
    """(segment ref, raw text) for every segment of a v3 `text`, in order.

    `text` is a string for one segment, else a list, nested when the passage is larger than a
    section. The ref is "" when the address of a segment cannot be told from the passage's.
    """
    if isinstance(text, str):
        return [(ref, text)]
    if spanning and len(spanning) == len(text):
        return [
            s for r, part in zip(spanning, text, strict=True) for s in _segments(r, part, depth)
        ]

    first = 1
    in_range = _RANGE.match(ref)
    address = _ADDRESS.search(ref)
    if in_range:
        parent, first = in_range[1], int(in_range[2])
    elif address and (depth is None or len(address[1].split(":")) < depth):
        parent = ref
    elif address and len(text) == 1:
        return _segments(ref, text[0], depth)  # a single segment sent as a list
    else:
        parent = ""

    segments = []
    for number, part in enumerate(text, start=first):
        child = f"{parent}:{number}" if parent else ""
        segments += _segments(child, part, depth)
    return segments


class SefariaBackend:
    gives_category = True  # a read's own answer names it

    def __init__(self, base_url: str = "", client: SefariaClient | None = None):
        """`base_url` is the run's Sefaria: a worker has no request to take it from."""
        self.client = client or SefariaClient(base_url=base_url or None)
        self.catalog = CatalogService(self.client)

    async def close(self) -> None:
        await self.client.close()

    async def find(self, query: str, *, book: str = "", limit: int = 10) -> list[Hit]:
        if book:
            found = await self.client.search_in_book(query, book, limit)
        else:
            found = await self.client.text_search(query, size=limit)
        if not isinstance(found, list):  # no results, or an unknown book
            return []
        # One place is found once for each of its versions.
        hits = {}
        for h in found:
            if h["ref"]:
                hits.setdefault(h["ref"], Hit(h["ref"], plain_text(h.get("text_snippet") or "")))
        return list(hits.values())

    async def browse(self, path: str = "") -> Listing:
        """A category's contents, a book by title, or else the titles that match."""
        if not path:
            index = await self.catalog._get_compiled_index()
            roots = [index["nodes_by_id"][node_id] for node_id in index["root_ids"]]
            return Listing("", "", [_entry(node) for node in roots])

        children = await self.catalog.get_children(path, limit=MAX_ENTRIES)
        if children["found"]:
            parent = children["parent"]
            return Listing(
                parent["title"],
                parent.get("heTitle") or "",
                [_entry(node) for node in children["children"]],
            )
        book = await self.catalog.get_node(path, identifier_type="title")
        if book["found"]:
            node = book["node"]
            return Listing(node["title"], node.get("heTitle") or "", is_book=True)
        matches = await self.catalog.search(path)
        return Listing(path, "", [_entry(m["node"]) for m in matches["results"]])

    async def _get(self, endpoint: str, ref: str, params=None):
        try:
            data = await self.client._get_json(f"{endpoint}/{quote(ref, safe='')}", params)
        except httpx.HTTPStatusError as error:
            if error.response.status_code >= 500:
                raise
            raise NotFound(ref) from error
        if isinstance(data, dict) and data.get("error"):
            raise NotFound(str(data["error"]))
        return data

    async def read(self, ref: str, translation: bool = True) -> Passage:
        # get_text() asks for one version and drops the Hebrew ref and the direction.
        data = await self._get("api/v3/texts", ref, {"version": ["source", "translation"]})
        name = data.get("ref") or ref

        versions = []
        for version in data.get("versions", []):
            segments = [
                Segment(segment_ref, plain_text(text))
                for segment_ref, text in _segments(
                    name,
                    version.get("text") or [],
                    data.get("textDepth"),
                    data.get("spanningRefs"),
                )
            ]
            if any(s.text for s in segments):
                versions.append(
                    Version(
                        version.get("versionTitle", ""),
                        version.get("actualLanguage") or version.get("language", ""),
                        version.get("direction", ""),
                        segments,
                    )
                )
        if not versions:
            raise NotFound(ref)

        total = max(len(v.segments) for v in versions)
        left_out = False
        if not translation:
            versions, left_out = source_only(versions)
        versions, kept = limit_passage(versions, MAX_PASSAGE_CHARS)
        return Passage(
            name,
            data.get("heRef", ""),
            versions,
            total,
            cut=kept < total,
            category=category_name(data.get("primary_category")),
            translation_left_out=left_out,
        )

    async def links(self, ref: str, work: str = "") -> Links:
        data = await self._get("api/links", ref, {"with_text": "0"})
        links = {
            link["sourceRef"]: Link(
                link["sourceRef"],
                link.get("category", ""),
                link.get("index_title") or "",
                link.get("sourceHeRef") or "",
            )
            for link in data
            if link.get("sourceRef")
        }
        found = list(links.values())
        commentaries = [link for link in found if link.category == "Commentary"]
        if work:
            found = of_work(found, work)
        elif len(found) > MAX_LINKS:  # the commentaries first, in turn
            others = [link for link in found if link.category != "Commentary"]
            turns = by_turns(commentaries)
            found = turns[:MAX_COMMENTARIES] + others + turns[MAX_COMMENTARIES:]
        return Links(found[:MAX_LINKS], count_works(commentaries))

    async def resolve(self, ref: str) -> Resolved | None:
        data = await self.client.strict_resolve_ref(ref)
        if not data:
            return None
        return Resolved(data["en"], data["he"], f"{self.client.base_url}/{data['url_ref']}")


def _entry(node: dict) -> Entry:
    path = node["path"]  # a list in the compiled index, a string in the catalog's answers
    path = path if isinstance(path, str) else "/".join(path)
    return Entry(path, node["title"], node.get("heTitle") or "")
