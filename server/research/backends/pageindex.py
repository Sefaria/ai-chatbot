"""
The search backend over the sefaria-pageindex service: the Sefaria library through its
PageIndex trees, as an MCP server over streamable HTTP with a bearer token.
Service: github.com/Sefaria/sefaria-pageindex (MIT, Sefaria).

What the service does not tell: the title of a text's version. A passage comes as Markdown, a
heading for each ref and under it one line of Hebrew or Aramaic and one of English, so the
versions here have a language and a direction and no title.

A run keeps a few connections, one for each call while it lasts, and closes them. A call that does not get through is tried
again on a new connection (the service restarts daily), within TOTAL_SECONDS. The token goes
into the Authorization header only, and no message here holds it, the address, a query or a ref.
"""

import asyncio
import json
import logging
import re

import httpx2
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from ..ledger import DEFAULT_BASE_URL
from ..quotes import plain_text
from ..report import ref_url
from .base import (
    MAX_ENTRIES,
    MAX_LINKS,
    MAX_PASSAGE_CHARS,
    BackendError,
    Entry,
    Hit,
    Link,
    Links,
    Listing,
    NotFound,
    Passage,
    Resolved,
    Segment,
    TooBroad,
    Version,
    by_turns,
    count_works,
    limit_passage,
    of_work,
    source_only,
)

logger = logging.getLogger("chat.research")

# The client libraries log each request and answer in full, with its queries and refs.
for _name in ("mcp.client", "fastmcp.client"):
    logging.getLogger(_name).setLevel(logging.CRITICAL)
for _name in ("httpx2", "httpcore2"):
    logging.getLogger(_name).setLevel(logging.WARNING)

CALL_SECONDS = 20  # one attempt at one call
TOTAL_SECONDS = 60  # one call with its retries
RETRY_DELAYS = (2, 5, 10)
CHECK_SECONDS = 5
CONCURRENT_CALLS = 4
# The service's largest answer, a part of a passage, is about 100 KB.
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_ARGUMENT_CHARS = 500
MAX_PARTS = 10
MAX_HITS = 30
MAX_LINK_CATEGORIES = 8
MAX_COMMENTARY_PAGES = 20  # of 40 links each
MAX_COMMENTARIES = 20  # of the links shown, when there are more than fit
MAX_WORK_PAGES = 80  # read through for one work that is no commentary
TOOLS = {
    "resolve_ref",
    "search_text",
    "route",
    "list_scopes",
    "get_structure",
    "get_content",
    "get_links",
}
# Which kinds of linked text to ask for first, when there are more links than fit.
_LINK_ORDER = (
    "Tanakh",
    "Mishnah",
    "Talmud",
    "Midrash",
    "Halakhah",
    "Tosefta",
    "Kabbalah",
    "Chasidut",
    "Jewish Thought",
    "Musar",
    "Responsa",
)
_HEADING = re.compile(r"^#{1,6} (.+)$")
_ESCAPED = re.compile(r"^\\(?=#|-|=|\*\*|```|~~~)")
_HEBREW = re.compile("[\u0590-\u05ff]")
_SLUG = re.compile(r"[a-z0-9][a-z0-9'’().,-]*")


class _Capped(httpx2.AsyncByteStream):
    def __init__(self, stream, over):
        self.stream, self.over = stream, over

    async def __aiter__(self):
        size = 0
        async for chunk in self.stream:
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                self.over()
                raise httpx2.ReadError("the answer is too large")
            yield chunk

    async def aclose(self) -> None:
        await self.stream.aclose()


class _Transport(httpx2.AsyncHTTPTransport):
    """Notes the HTTP status of the last answer and stops one that is too large."""

    def __init__(self):
        super().__init__()
        self.status: int | None = None
        self.too_large = False

    async def handle_async_request(self, request):
        response = await super().handle_async_request(request)
        self.status = response.status_code
        response.stream = _Capped(response.stream, self._over)
        return response

    def _over(self) -> None:
        self.too_large = True


class _Connection:
    """One MCP client and what was seen on its wire."""

    def __init__(self, url: str, token: str):
        self.wire = _Transport()
        transport = StreamableHttpTransport(
            url,
            auth=token or None,
            httpx_client_factory=self._http,
            max_sse_event_size=MAX_RESPONSE_BYTES,
        )
        self.client = Client(transport, timeout=CALL_SECONDS)
        self.open = False
        self._opening = asyncio.Lock()

    def _http(self, headers=None, auth=None, timeout=None, **_):
        return httpx2.AsyncClient(
            # Not compressed, so that the size limit is one on what is held in memory.
            headers={**(headers or {}), "Accept-Encoding": "identity"},
            auth=auth,
            timeout=timeout or httpx2.Timeout(CALL_SECONDS),
            transport=self.wire,
            follow_redirects=False,  # the token goes to the configured address only
        )

    async def connected(self) -> Client:
        async with self._opening:
            if not self.open:
                await self.client.__aenter__()
                self.open = True
        return self.client

    async def close(self) -> None:
        try:
            await asyncio.wait_for(self.client.close(), CHECK_SECONDS)
        except Exception as exc:
            logger.debug("pageindex close error=%s", type(exc).__name__)

    def why(self, exc: Exception) -> str:
        """Why it did not get through, in words that are safe to log."""
        if self.wire.too_large:
            return "the answer is too large"
        if self.wire.status in (401, 403):
            return f"the service refused the token (HTTP {self.wire.status})"
        if self.wire.status and self.wire.status >= 400:
            return f"HTTP {self.wire.status}"
        return f"no answer ({type(exc).__name__})"


async def check(url: str, token: str) -> str | None:
    """None when the service can be used, else why not."""
    if not url:
        return "PAGEINDEX_MCP_URL is not set"
    connection = None
    try:
        connection = _Connection(url, token)
        async with asyncio.timeout(CHECK_SECONDS):
            client = await connection.connected()
            offered = {tool.name for tool in await client.list_tools()}
    except Exception as exc:
        return connection.why(exc) if connection else f"bad address ({type(exc).__name__})"
    finally:
        if connection:
            await connection.close()
    if missing := TOOLS - offered:
        return f"the service lacks the tools {', '.join(sorted(missing))}"
    return None


def _well_formed(method):
    """An answer of another shape is an error of the service, never text of the library."""

    async def call(*args, **kwargs):
        try:
            return await method(*args, **kwargs)
        except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
            raise BackendError(f"an answer of another shape ({type(exc).__name__})") from None

    return call


def _string(value) -> str:
    if not isinstance(value, str):
        raise TypeError("not a string")
    return value


def _segments(ref: str, text: str) -> list[tuple[str, str, str]]:
    """(ref, Hebrew or Aramaic, English) for each passage of get_content's Markdown.

    A passage asked for alone has no heading: it is `ref`.
    """
    blocks: list[tuple[str, list[str]]] = [(ref, [])]
    for line in text.split("\n"):
        if heading := _HEADING.match(line):
            blocks.append((heading[1].strip(), []))
        elif line.strip():
            blocks[-1][1].append(_ESCAPED.sub("", line))

    segments = []
    for name, lines in blocks:
        if len(lines) == 2:  # written as the Hebrew line, then the English one
            hebrew, english = lines
        else:
            of_hebrew = [2 * len(_HEBREW.findall(x)) > len(x.replace(" ", "")) for x in lines]
            hebrew = " ".join(x for x, he in zip(lines, of_hebrew, strict=True) if he)
            english = " ".join(x for x, he in zip(lines, of_hebrew, strict=True) if not he)
        if hebrew or english:
            segments.append((name, plain_text(hebrew), plain_text(english)))
    return segments


class PageIndexBackend:
    is_pageindex = True  # a report of what it searched says so

    def __init__(self, url: str, token: str = "", base_url: str = ""):
        """`base_url` is the run's Sefaria, for links to what was read."""
        self.url, self._token = url, token
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        # Calls run beside each other, each on a connection of its own while it lasts, so that
        # one that fails, hangs or is given up takes no other with it.
        self._idle: list[_Connection] = []
        self._busy: set[_Connection] = set()
        self._closing: set[asyncio.Task] = set()
        self._slots = asyncio.Semaphore(CONCURRENT_CALLS)
        self._closes = 0  # a call that began before the last close() keeps and opens nothing

    async def close(self) -> None:
        self._closes += 1
        # One still connecting is left to its call: closed now, it would open all the same.
        opened = [connection for connection in self._busy if connection.open]
        self._busy.difference_update(opened)
        for connection in [*self._idle, *opened]:
            self._drop(connection)
        self._idle.clear()
        await asyncio.gather(*self._closing)

    def _drop(self, connection: _Connection) -> None:
        """Close it without waiting: whoever gave up on it has no time for that."""
        task = asyncio.create_task(connection.close())
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    async def _send(self, tool: str, args: dict, closes: int) -> tuple[str, bool]:
        """(text, is it an error) of one tool call, retried while it does not get through."""
        if not self.url:
            raise BackendError("PAGEINDEX_MCP_URL is not set")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + TOTAL_SECONDS
        delays = list(RETRY_DELAYS)
        while True:
            if self._closes != closes:
                raise BackendError("the backend was closed")
            connection = self._idle.pop() if self._idle else _Connection(self.url, self._token)
            self._busy.add(connection)
            answered = False
            try:
                async with asyncio.timeout(min(CALL_SECONDS, max(deadline - loop.time(), 0))):
                    client = await connection.connected()
                    if self._closes != closes:
                        raise BackendError("the backend was closed")
                    result = await client.call_tool_mcp(tool, args)
                text = result.content[0].text
                answered = True
                return text, bool(result.is_error)
            except Exception as exc:
                why = connection.why(exc)
                final = connection.wire.too_large or connection.wire.status in (401, 403)
                final = final or self._closes != closes
                if final or not delays or loop.time() + delays[0] >= deadline:
                    logger.warning("pageindex tool=%s failed: %s", tool, why)
                    raise BackendError(why) from None
            finally:
                if connection in self._busy:  # else close() has closed it
                    self._busy.remove(connection)
                    if answered and self._closes == closes:
                        self._idle.append(connection)
                    else:
                        self._drop(connection)
            await asyncio.sleep(delays.pop(0))

    async def _call(self, tool: str, **args) -> dict:
        args = {k: v[:MAX_ARGUMENT_CHARS] if isinstance(v, str) else v for k, v in args.items()}
        closes = self._closes  # read before the wait for a slot
        async with self._slots:
            text, is_error = await self._send(tool, args, closes)
        if is_error:
            if text.startswith("name a chapter"):
                raise TooBroad(tool)
            logger.warning("pageindex tool=%s answered with an error", tool)
            raise BackendError("the service answered with an error")
        value = json.loads(text)
        if not isinstance(value, dict):
            raise TypeError("not an object")
        return value

    async def _found(self, tool: str, **args) -> dict | None:
        """The answer, or None when the service holds no such thing."""
        answer = await self._call(tool, **args)
        return None if answer.get("not_found") else answer

    # --- find ---

    @_well_formed
    async def find(self, query: str, *, book: str = "", limit: int = 10) -> list[Hit]:
        args = {"query": query, "limit": min(limit + 5, MAX_HITS)}  # cards are dropped below
        if not book:
            answer = await self._found("search_text", **args)
        else:
            answer = await self._found("search_text", **args, work=book)
            if not answer:  # not a book: a category path, as browse names it
                answer = await self._found("search_text", **args, category=book)
        hits = {}
        for hit in answer["hits"] if answer else []:
            if hit["kind"] == "card":  # a description of a book, not a place in it
                continue
            snippet = plain_text(_string(hit["sentence"]))
            if hit["kind"] == "node":  # its sentence is a summary, not the library's words
                snippet = f"(summary) {snippet}"
            he_ref = _string(hit.get("he_ref") or "")
            hits.setdefault(hit["ref"], Hit(_string(hit["ref"]), snippet, he_ref))
        return list(hits.values())[:limit]

    # --- browse ---

    @_well_formed
    async def browse(self, path: str = "") -> Listing:
        """A category, a book, a place inside a book, or where to look for a few words."""
        path = path.strip().strip("/")
        if not path:
            top = [i for i in await self._items() if not i["category"].startswith("_")]
            return Listing("", "", [_category(item) for item in top])
        if await self._found("list_scopes", category=path):
            return await self._category(path)
        if work := await self._found("list_scopes", work=path):
            return await self._work(work)
        if _SLUG.fullmatch(path) and (listing := await self._structure(path)):
            return listing
        place = await self._found("resolve_ref", query=path)
        if place and place.get("type") != "work":
            listing = await self._structure(place["scope"], node=place["ref"])
            return listing or Listing(place["ref"], place["he_ref"], is_book=True)
        return await self._route(path)

    async def _items(self, **args) -> list[dict]:
        """The items of list_scopes, over its pages."""
        answer = await self._found("list_scopes", **args) or {"items": [], "pages": 1}
        items = list(answer["items"])
        for page in range(2, answer["pages"] + 1):
            if len(items) >= MAX_ENTRIES:
                break
            items += (await self._call("list_scopes", **args, page=page))["items"]
        return items[:MAX_ENTRIES]

    async def _category(self, path: str) -> Listing:
        parent, _, name = path.rpartition("/")
        above = await self._items(**({"category": parent} if parent else {}))
        he_title = next((i.get("he_title", "") for i in above if i.get("category") == path), "")
        entries = [
            _category(item) if "category" in item else _book(item)
            for item in await self._items(category=path)
        ]
        return Listing(name, he_title, entries)

    async def _work(self, work: dict) -> Listing:
        items = work["items"]
        whole = [item for item in items if "layout" not in item]
        if len(whole) == 1 and (listing := await self._structure(whole[0]["scope"])):
            return Listing(
                work["title"], listing.he_title, listing.entries, True, note=listing.note
            )
        entries = [
            Entry(i["scope"], i["title"], i.get("he_title", ""), f"{i['title']}, {i['range']}")
            for i in items[:MAX_ENTRIES]
        ]
        return Listing(work["title"], items[0].get("he_title", ""), entries, True)

    async def _structure(self, scope: str, node: str = "") -> Listing | None:
        args = {"scope": scope, **({"node": node} if node else {})}
        answer = await self._found("get_structure", **args)
        if not answer:
            return None
        children = list(answer["children"])
        page = 1
        while page < answer["pages"] and len(children) < MAX_ENTRIES:
            page += 1
            children += (await self._call("get_structure", **args, page=page))["children"]
        entries = []
        for child in children[:MAX_ENTRIES]:
            label = child.get("label", "")
            if label and child.get("label_source") in ("summary", "hint"):
                label = f"(summary) {label}"
            entries.append(Entry(child["ref"], "", child.get("he_ref", ""), label))
        more = answer["total_children"] - len(entries)
        note = f"{more} more are not listed. Search within the book to find them." if more else ""
        return Listing(
            node or answer["title"],
            answer["he_ref"] if node else answer["he_title"],
            entries,
            True,
            note=note,
        )

    async def _route(self, words: str) -> Listing:
        answer = await self._call("route", queries=[words], limit=10)
        entries = [
            Entry(s["ref"], s["title"], s.get("he_ref", ""), f"{s['path']}: {s['sentence']}")
            for s in answer["scopes"]
        ]
        note = "These are places to look, found by the words." if entries else ""
        return Listing(words, "", entries, note=note)

    # --- read ---

    @_well_formed
    async def read(self, ref: str, translation: bool = True) -> Passage:
        def size(text: str) -> int:
            """About what `text` will give: the whole of it, or each line in its source."""
            if translation:
                return len(text)
            return sum(len(hebrew or english) for _, hebrew, english in _segments(name, text))

        answer = await self._content(ref)
        name, he_ref, parts = answer["ref"], answer["he_ref"], answer.get("parts", 1)
        text, part = _string(answer["text"]), 1
        while part < min(parts, MAX_PARTS) and size(text) < MAX_PASSAGE_CHARS:
            part += 1
            text += _string((await self._content(ref, part=part))["text"])
        segments = _segments(name, text)
        unread = part < parts
        if unread and len(segments) > 1:  # its end may be in the next part
            segments.pop()
        if not segments:
            raise NotFound(ref)

        versions = [
            Version("", language, direction, [Segment(s[0], s[column]) for s in segments])
            for column, language, direction in ((1, "he", "rtl"), (2, "en", "ltr"))
            if any(s[column] for s in segments)
        ]
        left_out = False
        if not translation:
            versions, left_out = source_only(versions)
        versions, kept = limit_passage(versions, MAX_PASSAGE_CHARS)
        total = 0 if unread else len(segments)  # 0: there are parts that were not read
        return Passage(
            name,
            he_ref,
            versions,
            total,
            cut=unread or kept < total,
            translation_left_out=left_out,
        )

    async def _content(self, ref: str, **args) -> dict:
        answer = await self._found("get_content", ref=ref, **args)
        if not answer:
            raise NotFound(ref)
        if "text" not in answer and answer.get("type") == "work":
            raise TooBroad(ref)
        return answer

    # --- links and resolve ---

    @_well_formed
    async def links(self, ref: str, work: str = "") -> Links:
        answer = await self._found("get_links", ref=ref)
        if not answer:
            raise NotFound(ref)
        whole = answer["pages"] == 1
        if whole:
            found = _links(answer["links"])
            commentaries = _links(x for x in answer["links"] if x.get("type") == "commentary")
        else:  # too many to show: the commentaries, all of them, then some of each kind
            commentaries = await self._pages(ref, MAX_COMMENTARY_PAGES, type="commentary")
        if work:
            wanted = of_work(commentaries, work)
            if not wanted:  # a work that is no commentary may be on any page
                found = found if whole else await self._pages(ref, MAX_WORK_PAGES)
                wanted = of_work(found, work)
            found = wanted
        elif not whole:
            kinds = await self._some_of_each(ref, answer["categories"])
            found = by_turns(commentaries)[:MAX_COMMENTARIES] + kinds
        links = {}
        for link in found:
            if len(links) == MAX_LINKS:
                break
            links.setdefault(link.ref, link)
        return Links(links.values(), count_works(commentaries))

    async def _pages(self, ref: str, most: int, **args) -> list[Link]:
        def page(number: int):
            return self._call("get_links", ref=ref, page=number, **args)

        first = await page(1)
        numbers = range(2, min(first["pages"], most) + 1)
        rest = await asyncio.gather(*map(page, numbers))
        return _links(link for answer in (first, *rest) for link in answer["links"])

    async def _some_of_each(self, ref: str, counts: dict) -> list[Link]:
        """Some of each kind of text, in turns.

        The service lists links in the alphabet's order, so the first ones alone would leave
        out whole kinds.
        """
        order = {category: i for i, category in enumerate(_LINK_ORDER)}
        kinds = sorted(counts, key=lambda c: order.get(c, len(order)))[:MAX_LINK_CATEGORIES]
        groups = [(await self._call("get_links", ref=ref, category=c))["links"] for c in kinds]
        return _links(
            group[turn]
            for turn in range(max(map(len, groups), default=0))
            for group in groups
            if turn < len(group)
        )

    @_well_formed
    async def resolve(self, ref: str) -> Resolved | None:
        answer = await self._found("resolve_ref", query=ref)
        if not answer:
            return None
        name = _string(answer["ref"])
        return Resolved(name, _string(answer["he_ref"]), ref_url(self.base_url, name))


def _links(found) -> list[Link]:
    return [
        Link(
            _string(x["ref"]),
            ", ".join(filter(None, [x["category"], x.get("type")])),
            x.get("work") or "",
        )
        for x in found
    ]


def _category(item: dict) -> Entry:
    path = item["category"]
    return Entry(path, path.rpartition("/")[2], item.get("he_title", ""))


def _book(item: dict) -> Entry:
    return Entry(item["title"], item["title"], item.get("he_title", ""))
