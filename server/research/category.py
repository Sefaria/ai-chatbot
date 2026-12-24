"""
A book's primary category on Sefaria ("Talmud", "Responsa"), for a backend whose read does not
give it. Asked beside the read, once a book in a run. A lookup that is slow or fails leaves ""
for that passage, and the next one of its book asks again.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TYPE_CHECKING
from urllib.parse import quote

from chat.V2.agent.sefaria_client import SefariaClient

if TYPE_CHECKING:
    from .backends.base import Passage

LOOKUP_SECONDS = 3  # most answers take under one
MAX_CATEGORY_CHARS = 50
# The place at the end of a ref: "1", "2a:3", "1:15a", "3.1-4".
_PLACE = re.compile(r"[ .]\d+[ab]?(?:[ .:–-]+\d+[ab]?)*$")


def category_name(value) -> str:
    """`primary_category` as Sefaria sent it, or "" when it is not a usable name."""
    name = value.strip() if isinstance(value, str) else ""
    return name if len(name) <= MAX_CATEGORY_CHARS else ""


def book_of(ref: str) -> str:
    return _PLACE.sub("", " ".join(ref.replace("_", " ").split())).casefold()


class Categories:
    """The lookups of one run."""

    def __init__(self, base_url: str = ""):
        """`base_url` is the run's Sefaria."""
        self.base_url = base_url
        self._client: SefariaClient | None = None
        self._books: dict[str, asyncio.Task] = {}
        self._tasks: set[asyncio.Task] = set()

    async def read(self, read: Callable[[str], Awaitable["Passage"]], ref: str) -> "Passage":
        """`read(ref)`, with the category of its book looked up meanwhile."""
        book = book_of(ref)
        task = self._books.get(book)
        first = task is None
        if first:
            task = self._books[book] = asyncio.create_task(self._lookup(ref))
            self._tasks.add(task)
        try:
            passage = await read(ref)
        except BaseException:
            if first:  # the ref may be what was wrong: a sound one of this book asks again
                self._books.pop(book, None)
            raise
        category = await asyncio.shield(task)
        named = book_of(passage.ref)  # the library's own spelling
        if category:
            self._books.setdefault(named, task)
        elif self._books.get(book) is task:
            del self._books[book]
        return replace(passage, category=category)

    async def _lookup(self, ref: str) -> str:
        try:
            async with asyncio.timeout(LOOKUP_SECONDS):
                if self._client is None:
                    self._client = SefariaClient(
                        base_url=self.base_url or None, timeout=LOOKUP_SECONDS
                    )
                # One version keeps the answer small; the category is a field beside it.
                data = await self._client._get_json(
                    f"api/v3/texts/{quote(ref, safe='')}", {"version": "primary"}
                )
            return category_name(data.get("primary_category"))
        except Exception:  # nothing is logged: errors of HTTP calls hold the ref
            return ""

    async def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        self._books.clear()
        client, self._client = self._client, None
        if client:
            await client.close()
