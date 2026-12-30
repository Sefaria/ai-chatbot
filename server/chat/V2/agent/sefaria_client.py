"""
Sefaria API client — async HTTP interface to the Sefaria REST APIs.

This is the lowest layer in the tool-call stack:

    Claude Agent SDK → tool handler → SefariaToolExecutor → SefariaClient → HTTP

One base URL is used:
- base_url (sefaria.org): texts, search, calendar, links, manuscripts, semantic search, etc.

Response optimization methods (_optimize_*) strip large/unnecessary fields
from API responses before they're sent back to Claude, keeping token usage low.
"""

import asyncio
import base64
import html
import json
import logging
import os
import re
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import httpx

from ...sefaria_base_url import request_sefaria_base_url
from .source_sheet_serializer import (
    SHEET_ATTRIBUTION,
    attributed_summary,
    merge_source_sheet_sources,
    prepare_source_sheet_sources,
    serialize_source_sheet_payload,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Base URL configuration — supports both public Sefaria and local k8s service
# ---------------------------------------------------------------------------


DEFAULT_SEFARIA_BASE_URL = "https://www.sefaria.org"

# Sefaria/<service> (<env>) is the format the Sefaria API expects from first-party callers.
USER_AGENT = "Sefaria/library-assistant"


def _sanitize(value: str) -> str:
    # Parentheses would break the "(<env>)" token and CR/LF could inject a header.
    return value.replace("(", "").replace(")", "").replace("\r", "").replace("\n", "").strip()


def _user_agent() -> str:
    """Append ``settings.ENVIRONMENT`` when it is set.

    ``SEFARIA_USER_AGENT_SERVICE`` replaces the service name, so the public MCP server
    can identify itself as ``Sefaria/mcp``. The MCP process runs without Django
    settings, so ``ENVIRONMENT`` is then read from the environment directly. Settings
    are imported lazily so this module can be imported before Django is configured.
    """
    from django.conf import settings

    service = _sanitize(os.environ.get("SEFARIA_USER_AGENT_SERVICE", ""))
    base = f"Sefaria/{service}" if service else USER_AGENT
    if settings.configured:
        env = str(getattr(settings, "ENVIRONMENT", "") or "")
    else:
        env = os.environ.get("ENVIRONMENT", "")
    env = _sanitize(env)
    return f"{base} ({env})" if env else base


def _get_configured_sefaria_base_url() -> str:
    """The deployment's Sefaria: `SEFARIA_API_BASE_URL`, else production."""
    return os.environ.get("SEFARIA_API_BASE_URL") or DEFAULT_SEFARIA_BASE_URL


def _get_default_sefaria_base_url() -> str:
    """The current request's Sefaria when it has an allowed one (see
    chat/sefaria_base_url.py), else the deployment's."""
    return request_sefaria_base_url() or _get_configured_sefaria_base_url()


_API_KEY_PATTERN = re.compile(r"[A-Za-z0-9_\-]{8,256}")
_warned_bad_keys: set[str] = set()

# x-api-key is sent only over https, and only to an exact host allowlist: the host of the
# client's Sefaria API base URL plus its www/apex counterpart (when that host is in one of
# _SEFARIA_DOMAINS), plus SEFARIA_API_KEY_EXTRA_HOSTS (comma-separated exact hostnames, e.g. an
# in-cluster service). The base URL follows the request's allowed Sefaria (see
# chat/sefaria_base_url.py), so the Hebrew and preprod sites get the key too. Other subdomains
# get no key. A plain-http URL, or a redirect to one, never carries the key. Hosts in
# MANUSCRIPT_IMAGE_HOSTS are never approved.
_SEFARIA_DOMAINS = ("sefaria.org", "sefaria.org.il", "sefariapreprod.org", "sefariapreprod-il.org")


def _read_api_key(env_var: str) -> str:
    """Return the key in ``env_var``, or "" when unset, blank or malformed.

    A key that is not a plain token (letters, digits, ``_``, ``-``; 8-256 characters) is
    dropped with a constant warning, once per variable, so a stray CR/LF or space can never
    reach a header. Never log the value.
    """
    key = os.environ.get(env_var, "").strip()
    if not key or _API_KEY_PATTERN.fullmatch(key):
        return key
    if env_var not in _warned_bad_keys:
        _warned_bad_keys.add(env_var)
        logger.warning("%s is malformed; requests are sent without x-api-key", env_var)
    return ""


def _get_sefaria_api_key() -> str:
    """The chatbot's key, from SEFARIA_API_KEY."""
    return _read_api_key("SEFARIA_API_KEY")


# Cauldrons check keys against the dev key registry, which does not know the production
# key in SEFARIA_API_KEY. A deployment that serves cauldrons (a PR preview, chat-dev) sets
# SEFARIA_API_KEY_CAULDRON to a dev-registry key; it is used only when the base URL is a
# cauldron, so production hosts never see it.
_CAULDRON_DOMAIN = ".cauldron.sefaria.org"


def _is_cauldron_base_url(base_url: str) -> bool:
    host = (urlsplit(base_url).hostname or "").lower().rstrip(".")
    return host.endswith(_CAULDRON_DOMAIN) and host != "www" + _CAULDRON_DOMAIN


def _get_chatbot_api_key(base_url: str) -> str:
    """SEFARIA_API_KEY_CAULDRON for a cauldron base URL when it is set and valid, else SEFARIA_API_KEY."""
    if _is_cauldron_base_url(base_url):
        cauldron_key = _read_api_key("SEFARIA_API_KEY_CAULDRON")
        if cauldron_key:
            return cauldron_key
    return _get_sefaria_api_key()


def _get_mcp_sefaria_api_key() -> str | None:
    """The MCP server's key, from MCP_SEFARIA_API_KEY; None when there is none.

    The chatbot never sends MCP_SEFARIA_API_KEY and the MCP process never sends SEFARIA_API_KEY.
    """
    return _read_api_key("MCP_SEFARIA_API_KEY") or None


def _validated(key: str | None) -> str:
    key = (key or "").strip()
    return key if _API_KEY_PATTERN.fullmatch(key) else ""


def _base_url_key_hosts(base_url: str) -> set[str]:
    """The base URL's host and its www/apex counterpart; empty unless it is a Sefaria host.

    A base URL outside _SEFARIA_DOMAINS (local, in-cluster, staging) gets the key only via
    SEFARIA_API_KEY_EXTRA_HOSTS.
    """
    host = (urlsplit(base_url).hostname or "").lower().rstrip(".")
    if not any(host == d or host.endswith("." + d) for d in _SEFARIA_DOMAINS):
        return set()
    apex = host[4:] if host.startswith("www.") else host
    return {host, apex, "www." + apex}


def _api_key_host_approved(url: httpx.URL, base_url: str, allow_extra_hosts: bool = True) -> bool:
    """https only, no userinfo, and the base URL's port (443 unless it names one).

    ``allow_extra_hosts=False`` (the cauldron key) approves only the base URL's own hosts.
    """
    if url.scheme != "https" or url.userinfo:
        return False
    if (url.port or 443) != (urlsplit(base_url).port or 443):
        return False
    host = (url.host or "").lower().rstrip(".")
    if not host or host in MANUSCRIPT_IMAGE_HOSTS:
        return False
    extra = (
        {
            h.strip().lower().rstrip(".")
            for h in os.environ.get("SEFARIA_API_KEY_EXTRA_HOSTS", "").split(",")
            if h.strip()
        }
        if allow_extra_hosts
        else set()
    )
    return host in extra or host in _base_url_key_hosts(base_url)


_UNSET: Any = object()


# Mapping from Sefaria search filter paths to human-friendly dictionary names.
# Used by search_in_dictionaries to scope search to lexicon categories.
LEXICON_MAP = {
    "Reference/Dictionary/Jastrow": "Jastrow Dictionary",
    "Reference/Dictionary/Klein Dictionary": "Klein Dictionary",
    "Reference/Dictionary/BDB": "BDB Dictionary",
    "Reference/Dictionary/BDB Aramaic": "BDB Aramaic Dictionary",
    "Reference/Encyclopedic Works/Kovetz Yesodot VaChakirot": "Kovetz Yesodot VaChakirot",
}

LEXICON_SEARCH_FILTERS = list(LEXICON_MAP.keys())

# Upper bound on the per-instance ref-resolution cache. Once this many distinct
# refs are cached, new refs are still resolved but no longer stored, so the cache
# of a long-lived client cannot grow without bound.
REF_CACHE_MAX_SIZE = 512

# get_manuscript_image fetches a caller-supplied URL, so it is limited to the host
# /api/manuscripts returns image URLs on, and to a size that covers its full-resolution
# scans (observed up to ~6 MB).
MANUSCRIPT_IMAGE_HOSTS = frozenset({"manuscripts.sefaria.org"})
MAX_MANUSCRIPT_IMAGE_BYTES = 10_000_000

# Minimum number of completions to request from the name API in search_topics.
# The API returns ref/text completions first for book-name queries, which we drop
# by type; a wide window keeps the real Topic from being crowded out.
TOPIC_NAME_FETCH_FLOOR = 25

# ---------------------------------------------------------------------------
# Ref fallback helpers — construct a usable ref dict from a tref string when
# the /api/ref endpoint is unavailable (e.g. not yet deployed to production).
# ---------------------------------------------------------------------------

_REF_SECTION_RE = re.compile(r"^(.+?)[\s.](\d[\w:.\-–]*)$")
_REF_DOTTED_RE = re.compile(r"^(.+?)\.(\d[\w.\-–]*)$")


def _fallback_ref_to_url(tref: str) -> str | None:
    """Convert a tref to its URL-safe dotted form, or None if not recognisable."""
    m = _REF_SECTION_RE.match(tref)
    if not m:
        return None
    book = re.sub(r"\s+", "_", m.group(1).strip())
    section = m.group(2).replace(":", ".")
    return f"{book}.{section}"


def _fallback_ref_label(tref: str) -> str:
    """Prettify a dotted API-form ref to a display label.

    "Genesis.1.1"       → "Genesis 1:1"
    "Mishnah_Shabbat.7" → "Mishnah Shabbat 7"
    "Genesis 1:1"       → "Genesis 1:1"  (already human-readable)
    """
    if re.search(r"\s", tref):
        return tref
    m = _REF_DOTTED_RE.match(tref)
    if not m:
        return tref
    book = m.group(1).replace("_", " ")
    section = m.group(2).replace(".", ":")
    return f"{book} {section}"


def _fallback_ref(tref: str) -> dict | None:
    """Build a minimal ref dict from a tref without hitting the API.

    Returns {is_ref, url_ref, en, he} when the tref looks like a valid ref,
    or None when it cannot be parsed as one.
    """
    url_ref = _fallback_ref_to_url(tref)
    if not url_ref:
        return None
    return {
        "is_ref": True,
        "url_ref": url_ref,
        "en": _fallback_ref_label(tref),
        "he": "",
    }


class SheetNotFound(ValueError):
    """Sefaria reports that a sheet does not exist."""


class SefariaClient:
    """Async HTTP client for the Sefaria REST API.

    Lazily creates an httpx.AsyncClient and reuses it for connection pooling.
    The client is bound to the current event loop — if the loop changes
    (e.g. asyncio.run in a new thread), a fresh client is created.
    """

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float = 30.0,
        api_key: str | None = _UNSET,
    ):
        """``api_key`` defaults to SEFARIA_API_KEY (SEFARIA_API_KEY_CAULDRON for a cauldron
        base URL); pass ``None`` to never send one (MCP)."""
        self.base_url = (base_url or _get_default_sefaria_base_url()).rstrip("/")
        self._api_key = (
            _get_chatbot_api_key(self.base_url) if api_key is _UNSET else _validated(api_key)
        )
        # The cauldron key never goes to SEFARIA_API_KEY_EXTRA_HOSTS, only to the cauldron itself.
        self._is_cauldron_key = (
            api_key is _UNSET
            and bool(self._api_key)
            and self._api_key != _get_sefaria_api_key()
            and _is_cauldron_base_url(self.base_url)
        )
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None
        self._user_id: str | None = None
        self._session_token: str | None = None
        self._ref_cache: dict[str, dict | None] = {}

    @property
    def user_id(self) -> str | None:
        """The signed-in Sefaria user this client acts for, if any."""
        return self._user_id

    def set_user_session(self, user_id: str | None, session_token: str | None) -> None:
        """Store per-request auth context for endpoints that require user session access."""
        self._user_id = user_id
        self._session_token = session_token

    async def close(self):
        """Close the HTTP client and release connections."""
        if self._client:
            await self._client.aclose()
            self._client = None
            self._client_loop = None

    async def _attach_api_key(self, request: httpx.Request) -> None:
        request.headers.pop("x-api-key", None)
        if self._api_key and _api_key_host_approved(
            request.url, self.base_url, allow_extra_hosts=not self._is_cauldron_key
        ):
            request.headers["x-api-key"] = self._api_key

    async def _get_client(self) -> httpx.AsyncClient:
        """Get an AsyncClient bound to the current event loop.

        If the event loop changed (e.g. different thread), close the old
        client and create a new one to avoid "attached to a different loop" errors.
        """
        loop = asyncio.get_running_loop()
        if self._client and self._client_loop is loop and not loop.is_closed():
            return self._client

        if self._client:
            try:
                await self._client.aclose()
            except Exception:
                pass

        # The key is attached per request, only for approved hosts. The hook runs again
        # for every redirect hop and removes a header copied from the earlier request.
        self._client = httpx.AsyncClient(
            timeout=self.timeout,
            headers={"User-Agent": _user_agent()},
            event_hooks={"request": [self._attach_api_key]},
        )
        self._client_loop = loop
        return self._client

    async def get_text(self, reference: str) -> dict[str, Any]:
        """Retrieve text content from a specific reference."""
        encoded_ref = quote(reference)

        data = await self._get_json(f"api/v3/texts/{encoded_ref}", {})
        return self._optimize_text_response(data)

    async def text_search(
        self, query: str, filters: list[str] | None = None, size: int = 10
    ) -> list[dict[str, Any]] | dict[str, Any]:
        """Search across the Jewish library.

        Uses Sefaria's Elasticsearch wrapper. Searches remain scoped to the
        requested filters; if no results are found, a no-results payload is returned.
        """
        data = await self._search(query, filters, size)
        results = self._format_search_results(data, filters)

        if results:
            return results

        if filters:
            filter_summary = ", ".join(filters)
            suggestion = (
                "No texts found matching this query within the requested book or filter scope "
                f"({filter_summary}). Consider using different keywords, a nearby title, or a broader "
                "search term. If searching in Hebrew, try the exact phrase from the source text."
            )
        else:
            suggestion = (
                "No texts found matching this query. Consider using different keywords or trying a "
                "broader search term. If searching in Hebrew, try the exact phrase from the source text."
            )

        return {
            "no_results": True,
            "query": query,
            "suggestion": suggestion,
        }

    async def get_current_calendar(self) -> dict[str, Any]:
        """Get current Jewish calendar information."""
        calendar_data = await self._get_json("api/calendars")
        return {**calendar_data, "Gregorian Date": datetime.now().isoformat()}

    async def semantic_search(
        self, query: str, filters: dict[str, Any] | None = None, limit: int = 10
    ) -> dict[str, Any]:
        """Semantic (KNN) search via Sefaria's /api/knn-search endpoint.

        Supports English and Hebrew queries. Returns a 404 gracefully if
        the embeddings service is unavailable.
        """
        payload: dict[str, Any] = {
            "query": query,
            "result_limit": limit,
            "linked_ref_limit": limit,
            "include_linked_refs": True,
        }
        if filters:
            payload["filters"] = filters

        headers = {"Content-Type": "application/json"}
        url = f"{self.base_url}/api/knn-search"
        client = await self._get_client()

        try:
            response = await client.post(url, json=payload, headers=headers)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return {
                    "error": "Semantic search is currently unavailable.",
                    "suggestion": "Use specific_keyword_search instead for keyword-based search.",
                }
            raise

    async def get_links_between_texts(
        self, reference: str, with_text: str = "0", category: str | None = None
    ) -> list[dict[str, Any]]:
        """Find cross-references to a text passage."""
        encoded_ref = quote(reference)
        params = {"with_text": with_text}
        if category:
            params["category"] = category
        data = await self._get_json(f"api/links/{encoded_ref}", params)
        return self._optimize_links_response(data)

    async def search_in_book(self, query: str, book_name: str, size: int = 10) -> Any:
        """Search within a specific book."""
        filter_path = await self.clarify_search_path_filter(book_name)
        if not filter_path:
            return {"error": f"Could not find valid filter path for book '{book_name}'"}
        return await self.text_search(query, [filter_path], size)

    async def search_in_dictionaries(self, query: str) -> list[dict[str, Any]]:
        """Search within Jewish reference dictionaries."""
        response = await self._search(query, LEXICON_SEARCH_FILTERS, 8)
        hits = response.get("hits", {}).get("hits", [])

        return [
            {
                "ref": hit.get("_source", {}).get("ref"),
                "headword": (hit.get("_source", {}).get("titleVariants") or [None])[0],
                "lexicon_name": LEXICON_MAP.get(
                    hit.get("_source", {}).get("path", ""), hit.get("_source", {}).get("path", "")
                ),
                "text": hit.get("_source", {}).get("exact"),
            }
            for hit in hits
        ]

    async def get_english_translations(self, reference: str) -> dict[str, Any]:
        """Get all available English translations for a reference."""
        encoded_ref = quote(reference)
        data = await self._get_json(f"api/v3/texts/{encoded_ref}", {"version": "english|all"})

        english_translations = [
            {"versionTitle": version.get("versionTitle", ""), "text": version.get("text", "")}
            for version in data.get("versions", [])
        ]

        return {"reference": reference, "englishTranslations": english_translations}

    async def get_topic_details(
        self, topic_slug: str, with_links: bool = False, with_refs: bool = False
    ) -> dict[str, Any]:
        """Get detailed information about a topic."""
        encoded_slug = quote(topic_slug)
        params = {}
        if with_links:
            params["with_links"] = "1"
        if with_refs:
            params["with_refs"] = "1"

        data = await self._get_json(f"api/v2/topics/{encoded_slug}", params)
        return self._optimize_topics_response(data)

    async def get_library_index(self) -> list[dict[str, Any]]:
        """Get the full library index tree from Sefaria."""
        data = await self._get_json("api/index", {"include_authors": "1"})
        if not isinstance(data, list):
            raise ValueError("Expected api/index to return a top-level list")
        return data

    async def clarify_name_argument(
        self, name: str, limit: int | None = None, type_filter: str | None = None
    ) -> dict[str, Any]:
        """Validate and autocomplete text names."""
        encoded_name = quote(name)
        params = {}
        if limit is not None:
            params["limit"] = str(limit)
        if type_filter:
            params["type"] = type_filter

        return await self._get_json(f"api/name/{encoded_name}", params)

    async def _get_canonical_titles(self, slug: str) -> dict[str, str] | None:
        """Return the topic page's canonical primaryTitle as {"en", "he"}, or None.

        The name autocomplete title can differ from the actual topic page title
        (e.g. name API returns "Parenting" for slug "education", but the page
        /topics/education has primaryTitle "Education"). Fetching the topic doc
        lets callers display a title — in either language — that matches the page
        they link to. Returns None only when the page has no title at all.

        When primaryTitle is missing a language, falls back to the titles array
        for that language — some topics have titles not marked as primary. This
        fallback applies symmetrically to en and he, since either can be absent.
        """
        try:
            data = await self._get_json(f"api/v2/topics/{quote(slug)}")
            primary = data.get("primaryTitle") or {}
            titles = data.get("titles", [])
            en = primary.get("en") or self._title_from_titles_array(titles, "en")
            he = primary.get("he") or self._title_from_titles_array(titles, "he")
            if not en and not he:
                return None
            return {"en": en, "he": he}
        except (httpx.HTTPStatusError, httpx.RequestError):
            return None

    @staticmethod
    def _title_from_titles_array(titles: list[dict[str, str]], lang: str) -> str:
        """First non-empty title text for `lang` in a topic doc's titles array."""
        for t in titles:
            if t.get("lang") == lang:
                text = t.get("text", "")
                if text:
                    return text
        return ""

    async def search_topics(
        self, query: str, limit: int = 5, pool: str | None = None
    ) -> list[dict[str, str]]:
        """Search for topics by name. Returns [{title, slug}, ...].

        Tries the name autocomplete API first. If no topics are found, falls
        back to a direct slug lookup (e.g. "Shabbat" matches the tractate in
        autocomplete but the topic exists at api/v2/topics/shabbat).

        If pool is given (e.g. "library"), only topics whose name-API
        completion lists that pool in its topic_pools are returned. Pool
        membership comes solely from the name API response — no extra call is
        needed to filter. For the surviving candidates, the canonical page
        title (primaryTitle.en and .he) is fetched and used so the displayed
        title matches the topic page; pool results therefore also carry the
        Hebrew title under "he" for Hebrew-interface callers. When pool
        filtering is active the slug-fallback path is skipped, since it can
        surface bare topic docs that are not real library topics.
        """
        candidates = await self._fetch_topic_name_candidates(query, limit)

        if pool:
            return await self._filter_candidates_by_pool(candidates, pool, limit)

        topics = [
            {"title": candidate["title"], "slug": candidate["slug"]} for candidate in candidates
        ][:limit]
        if topics:
            return topics

        return await self._lookup_topic_by_slug_fallback(query.split())

    async def _fetch_topic_name_candidates(self, query: str, limit: int) -> list[dict[str, Any]]:
        """Query the name-autocomplete API and return raw Topic-type candidates."""
        encoded = quote(query)
        # The name API interleaves ref/text completions that we drop by type. For
        # queries that collide with a book/tractate name (e.g. "Shabbat", "Chullin"),
        # those refs fill the first slots and crowd the real Topic past a small
        # limit. Request a wide window so Topics survive the type+pool filter; we
        # still return at most `limit` topics.
        fetch_limit = max(limit, TOPIC_NAME_FETCH_FLOOR)
        params = {"limit": str(fetch_limit)}
        data = await self._get_json(f"api/name/{encoded}", params)
        completions = data.get("completion_objects", [])
        return [
            {
                "title": c.get("title", ""),
                "he": c.get("he", ""),
                "slug": c.get("key", ""),
                "topic_pools": c.get("topic_pools") or [],
                "is_primary": bool(c.get("is_primary")),
            }
            for c in completions
            if c.get("type") in {"Topic", "PersonTopic", "AuthorTopic"} and c.get("key")
        ]

    async def _filter_candidates_by_pool(
        self, candidates: list[dict[str, Any]], pool: str, limit: int
    ) -> list[dict[str, str]]:
        """Filter name-API candidates to `pool` and fetch each one's canonical title."""
        # Primary entries first so topics[0] is always the best match. Filter to
        # the pool and slice to `limit` BEFORE fetching canonical titles, so the
        # extra api/v2/topics calls stay bounded (the appetizer's 5s budget).
        sorted_candidates = sorted(candidates, key=lambda c: 0 if c["is_primary"] else 1)
        in_pool = [c for c in sorted_candidates if pool in c["topic_pools"]][:limit]
        results = []
        for candidate in in_pool:
            canonical = await self._get_canonical_titles(candidate["slug"])
            title = (canonical and canonical["en"]) or candidate["title"]
            he = (canonical and canonical["he"]) or candidate.get("he", "")
            results.append({"title": title, "slug": candidate["slug"], "he": he})
        return results

    async def _lookup_topic_by_slug_fallback(self, query_words: list[str]) -> list[dict[str, str]]:
        """Try a direct api/v2/topics/{slug} lookup, e.g. "Shabbat" matches the
        tractate in autocomplete but the topic exists at api/v2/topics/shabbat.

        Sefaria topic slugs are lowercase-hyphenated, but don't always cover the
        full query (e.g. "Laws of Shabbat" is filed at just "shabbat"). Recurses,
        dropping the leading word each time, until a match is found or no words
        remain — bounded by the (small) word count of the query.
        """
        if not query_words:
            return []
        slug = "-".join(w.lower() for w in query_words)
        try:
            topic_data = await self._get_json(f"api/v2/topics/{quote(slug)}")
            if topic_data.get("slug"):
                title = topic_data.get("primaryTitle", {}).get("en", " ".join(query_words))
                return [{"title": title, "slug": topic_data["slug"]}]
        except (httpx.HTTPStatusError, httpx.RequestError):
            pass
        return await self._lookup_topic_by_slug_fallback(query_words[1:])

    async def clarify_search_path_filter(self, book_name: str) -> str | None:
        """Convert a book name into a search filter path."""
        encoded_name = quote(book_name)
        url = f"{self.base_url}/api/search-path-filter/{encoded_name}"

        try:
            client = await self._get_client()
            response = await client.get(url)
            if response.status_code != 200:
                return None
            data = response.json()
            if isinstance(data, str):
                return data.strip() or None
            return None
        except Exception:
            return None

    async def get_available_manuscripts(self, reference: str) -> dict[str, Any]:
        """Get manuscript metadata for a text passage."""
        encoded_ref = quote(reference)
        return await self._get_json(f"api/manuscripts/{encoded_ref}")

    async def get_manuscript_image(
        self, image_url: str, manuscript_title: str | None = None
    ) -> dict[str, Any]:
        """Download a manuscript image.

        ``image_url`` comes from the caller, and on the public MCP server that is anyone,
        so only Sefaria's manuscript host is fetched: no other hosts, no redirects, image
        content only, and at most ``MAX_MANUSCRIPT_IMAGE_BYTES``. Anything looser lets a
        caller make this server fetch internal URLs and read back the response.
        """
        parsed = urlsplit(image_url)
        if (
            parsed.scheme != "https"
            or parsed.hostname not in MANUSCRIPT_IMAGE_HOSTS
            or parsed.port is not None
            or parsed.username is not None
        ):
            raise ValueError(
                "image_url must be a manuscript image URL on "
                + ", ".join(f"https://{host}" for host in sorted(MANUSCRIPT_IMAGE_HOSTS))
                + ", as returned by get_available_manuscripts"
            )

        client = await self._get_client()
        async with client.stream("GET", image_url, follow_redirects=False) as response:
            if response.status_code != 200:
                raise ValueError(
                    f"Manuscript image request failed with HTTP {response.status_code}"
                )

            content_type = response.headers.get("content-type", "")
            if not content_type.startswith("image/"):
                raise ValueError("Manuscript URL did not return an image")

            too_large = ValueError(
                f"Manuscript image is larger than {MAX_MANUSCRIPT_IMAGE_BYTES // 1_000_000} MB"
            )
            if int(response.headers.get("content-length") or 0) > MAX_MANUSCRIPT_IMAGE_BYTES:
                raise too_large
            content = bytearray()
            async for chunk in response.aiter_bytes():
                content.extend(chunk)
                if len(content) > MAX_MANUSCRIPT_IMAGE_BYTES:
                    raise too_large

        image_data = base64.b64encode(content).decode("utf-8")

        filename = parsed.path.split("/")[-1] or "manuscript.jpg"
        title = manuscript_title or f"Manuscript: {filename}"

        return {
            "success": True,
            "image_data": image_data,
            "mime_type": content_type,
            "size": len(content),
            "original_size": len(content),
            "was_resized": False,
            "filename": filename,
            "title": title,
            "source_url": image_url,
        }

    async def search_user_source_sheets(
        self, query: str | None = None, limit: int = 10
    ) -> dict[str, Any]:
        """Search the authenticated user's own source sheets."""
        user_id, session_token = self._require_user_session()
        encoded_user_id = quote(user_id, safe="")
        data = await self._get_json(
            f"api/sheets/user/{encoded_user_id}/date/0/0",
            headers={
                "Accept": "application/json",
                "X-Session-ID": session_token,
            },
        )

        sheets = data.get("sheets", []) if isinstance(data, dict) else []
        matching_sheets = self._filter_user_source_sheets(sheets, query)
        normalized_limit = self._normalize_sheet_limit(limit)

        if query and not matching_sheets:
            return {
                "query": query,
                "total_matches": 0,
                "total_sheets": len(sheets),
                "sheets": [],
                "suggestion": "No matching source sheets were found. Try a broader keyword or ask for recent source sheets instead.",
            }

        return {
            "query": query or "",
            "total_matches": len(matching_sheets),
            "total_sheets": len(sheets),
            "sheets": matching_sheets[:normalized_limit],
        }

    async def get_source_sheet(self, sheet_id: int | str) -> dict[str, Any]:
        """Load and optimize a source sheet by ID."""
        encoded_sheet_id = quote(str(sheet_id), safe="")
        headers = {"Accept": "application/json"}
        if self._session_token:
            headers["X-Session-ID"] = self._session_token

        data = await self._get_json(f"api/sheets/{encoded_sheet_id}", headers=headers)
        return self._optimize_source_sheet_response(data)

    async def get_source_sheet_refs(self, sheet_id: int | str) -> dict[str, Any]:
        """A sheet's owner, status and the refs Sefaria computed on its last save.

        ``includedRefs`` are its sources' refs; ``expandedRefs`` are the segments they cover,
        in normal form. Raises SheetNotFound when Sefaria says the sheet does not exist, and
        ValueError for any other error it reports.
        """
        headers = {"Accept": "application/json"}
        if self._session_token:
            headers["X-Session-ID"] = self._session_token
        data = await self._get_json(f"api/sheets/{quote(str(sheet_id), safe='')}", headers=headers)
        if not isinstance(data, dict) or "error" in data or "id" not in data:
            message = str(data.get("error") or "") if isinstance(data, dict) else ""
            # Sefaria's get_sheet: {"error": "Couldn't find sheet with id: <id>"}, with HTTP 200.
            if message.startswith("Couldn't find sheet"):
                raise SheetNotFound(message)
            raise ValueError(message or f"Unexpected response for source sheet {sheet_id}")
        return {
            "id": data.get("id"),
            "owner": data.get("owner"),
            "title": data.get("title") or "",
            "status": data.get("status"),
            "dateModified": data.get("dateModified") or "",
            "includedRefs": list(data.get("includedRefs") or []),
            "expandedRefs": list(data.get("expandedRefs") or []),
        }

    async def mint_social_token(self) -> str:
        """A Sefaria Social identity token for the signed-in user (Sefaria marks it via="mcp").

        Trades the 5-minute ``mcp`` token at ``POST /api/social/token``, which Sefaria accepts
        from the MCP on that one route. The token is returned, never logged.
        """
        _, session_token = self._require_user_session("Saving to Sefaria Social")
        client = await self._get_client()
        try:
            response = await client.post(
                f"{self.base_url}/api/social/token",
                headers={"Accept": "application/json", "X-Session-ID": session_token},
            )
        except httpx.HTTPError as exc:
            raise ValueError(
                f"Sefaria could not be reached to sign you in to Sefaria Social ({type(exc).__name__}). "
                "Try again in a minute."
            ) from exc
        if response.status_code == 200:
            token = (response.json() or {}).get("token")
            if isinstance(token, str) and token:
                return token
        if response.status_code == 429:
            raise ValueError(
                "Sefaria is limiting sign-ins to Sefaria Social for this account. Try again in a minute."
            )
        if response.status_code == 503:
            raise ValueError("Saving to Sefaria Social is not set up on this Sefaria site yet.")
        raise ValueError(
            f"Sefaria did not sign you in to Sefaria Social (HTTP {response.status_code}). Reconnect "
            "the Sefaria connector and try again; if it keeps failing, download the file and upload "
            "it on your Sefaria Social profile instead."
        )

    async def create_source_sheet(
        self, title: str, summary: str, sources: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Create a new authenticated source sheet."""
        _, session_token = self._require_user_session("create_source_sheet")
        payload = serialize_source_sheet_payload(
            title=title,
            summary=summary,
            sources=await self._hydrate_source_sheet_sources(sources),
        )
        data = await self._post_form_json(
            "api/sheets/",
            data={"json": json.dumps(payload, ensure_ascii=False)},
            headers={
                "Accept": "application/json",
                "X-Session-ID": session_token,
            },
        )
        return self._optimize_source_sheet_response(data)

    async def update_source_sheet(
        self,
        sheet_id: int | str,
        *,
        title: str | None = None,
        summary: str | None = None,
        sources: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Update one of the signed-in user's own sheets.

        Reads the sheet's current state and sends it back with the changes, carrying its
        ``dateModified`` as ``lastModified`` so Sefaria refuses the save if the sheet changed
        in between. Sefaria keeps the publishing status and refuses sheets the user does not
        own; see ``merge_source_sheet_sources`` for how ``sources`` is applied.
        """
        user_id, session_token = self._require_user_session("update_source_sheet")
        headers = {"Accept": "application/json", "X-Session-ID": session_token}
        sheet = await self._get_json(f"api/sheets/{quote(str(sheet_id), safe='')}", headers=headers)
        if not isinstance(sheet, dict) or "error" in sheet or "id" not in sheet:
            message = sheet.get("error") if isinstance(sheet, dict) else None
            raise ValueError(message or f"Source sheet {sheet_id} was not found")
        if str(sheet.get("owner")) != str(user_id):
            raise ValueError("You can only update your own source sheets")

        update: dict[str, Any] = {
            key: value for key, value in sheet.items() if key not in ("_id", "error")
        }
        update["lastModified"] = sheet.get("dateModified")
        if title is not None:
            update["title"] = title
        if summary is not None:
            # Keep the "Created with Claude." note on sheets that had it.
            existing_summary = (sheet.get("summary") or "").strip()
            update["summary"] = (
                attributed_summary(summary)
                if existing_summary.endswith(SHEET_ATTRIBUTION)
                else summary
            )
        if sources is not None:
            merged, next_node = merge_source_sheet_sources(
                sheet.get("sources", []), sources, int(sheet.get("nextNode") or 1)
            )
            missing_text = [i for i, s in enumerate(merged) if s.get("ref") and "text" not in s]
            payloads = await asyncio.gather(
                *[self._get_sheet_source_text(merged[i]["ref"]) for i in missing_text]
            )
            for i, payload in zip(missing_text, payloads, strict=True):
                merged[i]["text"] = self._build_sheet_text_block(payload)
            update["sources"] = merged
            update["nextNode"] = max(next_node, max(s["node"] for s in merged) + 1)

        client = await self._get_client()
        response = await client.post(
            f"{self.base_url}/api/sheets/",
            data={"json": json.dumps(update, ensure_ascii=False)},
            headers=headers,
        )
        try:
            data = response.json()
        except ValueError:
            data = None
        if not response.is_success and not (isinstance(data, dict) and data.get("error")):
            response.raise_for_status()
        # Sefaria reports a refused update in the body, sometimes with HTTP 200.
        if isinstance(data, dict) and data.get("error"):
            if data["error"] == "Sheet updated.":
                raise ValueError(
                    "The sheet changed while it was being updated; read it again and retry"
                )
            raise ValueError(data["error"])
        return self._optimize_source_sheet_response(data)

    async def list_topic_prompts(
        self,
        *,
        topic: str | list[str] | None = None,
        lang: str = "en",
        review_state: str | None = None,
        published: bool | None = None,
        ai_generated: bool | None = None,
        ref: str | None = None,
        query: str | None = None,
        id: str | None = None,
        limit: int = 25,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """List topic prompts through Sefaria's staff API (GET /api/admin/topic-prompts)."""
        params: list[tuple[str, str]] = [("lang", lang), ("limit", str(limit))]
        topics = [topic] if isinstance(topic, str) else topic or []
        params += [("topic", t) for t in topics if t]
        for key, value in (
            ("id", id),
            ("review_state", review_state),
            ("ref", ref),
            ("q", query),
            ("cursor", cursor),
        ):
            if value:
                params.append((key, value))
        for key, flag in (("published", published), ("ai_generated", ai_generated)):
            if flag is not None:
                params.append((key, "true" if flag else "false"))
        return await self._staff_request("GET", "api/admin/topic-prompts", params=params)

    async def update_topic_prompt(self, id: str, fields: dict[str, Any]) -> dict[str, Any]:
        """Edit one topic prompt (PATCH /api/admin/topic-prompts/<id>)."""
        return await self._staff_request(
            "PATCH", f"api/admin/topic-prompts/{quote(id, safe='')}", json=fields
        )

    async def _staff_request(self, method: str, endpoint: str, **kwargs: Any) -> dict[str, Any]:
        """Call a Sefaria staff API as the signed-in user, keeping its error message.

        A 409 includes the current version, which the caller must see to resolve the conflict.
        """
        _, session_token = self._require_user_session(endpoint)
        client = await self._get_client()
        response = await client.request(
            method,
            f"{self.base_url}/{endpoint}",
            headers={"Accept": "application/json", "X-Session-ID": session_token},
            **kwargs,
        )
        try:
            data = response.json()
        except ValueError:
            data = None
        if response.is_success and isinstance(data, dict):
            return data
        error = data.get("error") if isinstance(data, dict) else None
        message = f"Sefaria returned HTTP {response.status_code}: {error or response.reason_phrase}"
        if response.status_code in (401, 403):
            message += ". Topic prompt tools need a Sefaria staff account; sign in as staff."
        if response.status_code == 409 and isinstance(data, dict):
            message += f"\nCurrent version: {json.dumps(data.get('current'), ensure_ascii=False)}"
        raise RuntimeError(message)

    async def resolve_ref(self, tref: str) -> dict | None:
        """Resolve a tref into {is_ref, url_ref, en, he}, or None.

        First attempts /api/ref/<tref>. Only when that call fails or the
        endpoint is unavailable (e.g. not yet deployed) do we fall back to
        constructing a ref dict locally via _fallback_ref so trail links still
        render today. If the API responds and says the string is not a ref
        (is_ref: false), we return None rather than fabricating a link to an
        invalid Sefaria URL.

        Results (including negatives) are cached per instance to avoid
        redundant lookups of repeated refs within a turn.
        """
        if not tref:
            return None
        if tref in self._ref_cache:
            return self._ref_cache[tref]
        try:
            result = await self._fetch_ref(tref)
        except (httpx.HTTPError, ValueError):
            # API unavailable/failed — fall back to local parsing so links still render.
            result = _fallback_ref(tref)
        if len(self._ref_cache) >= REF_CACHE_MAX_SIZE:
            # Cache is full — evict the oldest entry (FIFO) so long conversations
            # keep caching recent refs instead of freezing at the first N.
            oldest_tref = next(iter(self._ref_cache))
            del self._ref_cache[oldest_tref]
        self._ref_cache[tref] = result
        return result

    async def strict_resolve_ref(self, tref: str) -> dict | None:
        """Resolve a tref using /api/ref only, with no local fallback.

        Use this for safety or correctness validation. The fallback in
        resolve_ref() is deliberately UI-friendly; this method is deliberately
        strict so invalid or unverified refs are not treated as valid links.
        """
        return await self._fetch_ref(tref)

    async def validate_refs(self, refs: list[str]) -> list[dict[str, Any]]:
        """Bulk validate text refs via /api/ref, returning per-item results."""
        results: list[dict[str, Any]] = []
        for ref in refs:
            try:
                ref_data = await self.strict_resolve_ref(ref)
            except Exception as exc:
                results.append(
                    {
                        "input": ref,
                        "is_valid": False,
                        "error": str(exc),
                    }
                )
                continue
            if not ref_data:
                results.append({"input": ref, "is_valid": False})
                continue
            results.append(
                {
                    "input": ref,
                    "is_valid": True,
                    "normalized": ref_data.get("en", ""),
                    "hebrew": ref_data.get("he", ""),
                    "url_ref": ref_data.get("url_ref", ""),
                }
            )
        return results

    async def _fetch_ref(self, tref: str) -> dict | None:
        """Fetch /api/ref/<tref> and return {is_ref, url_ref, en, he}, or None.

        Returns None when the API responds but reports the string is not a ref.
        Raises httpx.HTTPError/ValueError on transport or decode failures so the
        caller can distinguish "not a ref" from "could not reach the API".
        """
        encoded_ref = quote(tref)
        data = await self._get_json(f"api/ref/{encoded_ref}")
        if not isinstance(data, dict) or not data.get("is_ref"):
            return None
        return {
            "is_ref": True,
            "url_ref": data.get("url_ref", ""),
            "en": data.get("normalized", ""),
            "he": data.get("hebrew", ""),
        }

    # -------------------------------------------------------------------
    # Low-level HTTP helpers
    # -------------------------------------------------------------------

    async def _search(
        self, query: str, filters: list[str] | None = None, size: int = 8
    ) -> dict[str, Any]:
        """POST to Sefaria's Elasticsearch wrapper (es8 endpoint).

        Uses naive_lemmatizer field with slop=10 for fuzzy phrase matching,
        sorted by pagesheetrank (Sefaria's relevance score).
        """
        url = f"{self.base_url}/api/search-wrapper/es8"
        filter_list = filters or []
        # filter_fields must be the same length as filters; None means "path" field
        filter_fields = [None] * len(filter_list)

        payload = {
            "aggs": [],
            "field": "naive_lemmatizer",
            "filter_fields": filter_fields,
            "filters": filter_list,
            "query": query,
            "size": size,
            "slop": 10,
            "sort_fields": ["pagesheetrank"],
            "sort_method": "score",
            "sort_reverse": False,
            "sort_score_missing": 0.04,
            "source_proj": True,
            "type": "text",
        }

        client = await self._get_client()
        response = await client.post(
            url, json=payload, headers={"Content-Type": "application/json"}
        )
        response.raise_for_status()
        return response.json()

    async def _get_json(
        self,
        endpoint: str,
        params: dict[str, str | list[str]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """GET a JSON endpoint from the main Sefaria API."""
        url = f"{self.base_url}/{endpoint}"
        if params:
            filtered_params = {k: v for k, v in params.items() if v}
            if filtered_params:
                url = f"{url}?{urlencode(filtered_params, doseq=True)}"

        client = await self._get_client()
        response = await client.get(url, headers=headers)
        response.raise_for_status()
        return response.json()

    async def _post_form_json(
        self,
        endpoint: str,
        data: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> Any:
        """POST form-encoded data to the main Sefaria API and parse JSON response."""
        url = f"{self.base_url}/{endpoint}"
        client = await self._get_client()
        response = await client.post(url, data=data, headers=headers)
        response.raise_for_status()
        return response.json()

    # -------------------------------------------------------------------
    # Response optimizers — strip unnecessary fields to save tokens
    # -------------------------------------------------------------------

    def _optimize_text_response(self, data: Any) -> dict[str, Any]:
        """Keep only fields Claude needs from a /texts response."""
        if not isinstance(data, dict):
            return data

        essential_fields = {
            "ref",
            "versions",
            "spanningRefs",
            "sectionRef",
            "he",
            "text",
        }

        optimized = {k: v for k, v in data.items() if k in essential_fields}

        if isinstance(optimized.get("versions"), list):
            optimized["versions"] = [
                {
                    "text": v.get("text", ""),
                    "versionTitle": v.get("versionTitle", ""),
                    "languageFamilyName": v.get("languageFamilyName", ""),
                    "versionSource": v.get("versionSource", ""),
                }
                for v in optimized["versions"]
            ]

        return optimized

    def _optimize_links_response(self, data: Any) -> list[dict[str, Any]]:
        """Optimize links response."""
        if not isinstance(data, list):
            return data

        results = []
        for link in data:
            optimized = {
                "ref": link.get("ref", ""),
                "sourceRef": link.get("sourceRef", ""),
                "anchorText": link.get("anchorText", ""),
                "type": link.get("type", ""),
                "category": link.get("category", ""),
            }
            if isinstance(link.get("text"), str):
                text = link["text"]
                optimized["text"] = text[:500] + "..." if len(text) > 500 else text
            results.append(optimized)

        return results

    def _optimize_topics_response(self, data: Any) -> dict[str, Any]:
        """Optimize topics response."""
        if not isinstance(data, dict):
            return data

        essential_fields = {
            "slug",
            "titles",
            "description",
            "categoryDescription",
            "numSources",
            "primaryTitle",
            "image",
            "good_to_promote",
        }

        optimized = {k: v for k, v in data.items() if k in essential_fields}

        if isinstance(data.get("links"), list):
            optimized["links"] = data["links"][:10]

        if isinstance(data.get("refs"), list):
            optimized["refs"] = data["refs"][:10]
            optimized["refs_note"] = f"Showing first 10 of {len(data['refs'])} total refs"

        return optimized

    def _optimize_source_sheet_response(self, data: Any) -> dict[str, Any]:
        """Keep the parts of a source sheet that are useful for the model."""
        if not isinstance(data, dict):
            return data

        optimized_sources = []
        for source in data.get("sources", []):
            if not isinstance(source, dict):
                continue

            optimized_source = {}

            if source.get("node") is not None:
                optimized_source["node"] = source.get("node")
            if source.get("ref"):
                optimized_source["ref"] = source.get("ref")
            if source.get("heRef"):
                optimized_source["heRef"] = source.get("heRef")
            if source.get("outsideText"):
                optimized_source["outsideText"] = self._strip_sheet_html(source.get("outsideText"))
            if source.get("outsideBiText"):
                optimized_source["outsideBiText"] = {
                    key: self._strip_sheet_html(value)
                    for key, value in source.get("outsideBiText", {}).items()
                    if value
                }
            if source.get("comment"):
                optimized_source["comment"] = self._strip_sheet_html(source.get("comment"))
            if isinstance(source.get("text"), dict):
                optimized_source["text"] = {
                    key: self._strip_sheet_html(value)
                    for key, value in source["text"].items()
                    if value
                }

            if optimized_source:
                optimized_sources.append(optimized_source)

        return {
            "id": data.get("id"),
            "_id": data.get("_id"),
            "title": data.get("title", ""),
            "status": data.get("status", ""),
            "summary": data.get("summary", ""),
            "sheetUrl": self._build_sheet_url(data.get("id")),
            "owner": data.get("owner"),
            "ownerName": data.get("ownerName", ""),
            "source_count": len(optimized_sources),
            "sources": optimized_sources,
        }

    def _build_sheet_url(self, sheet_id: Any) -> str:
        """Build an absolute source sheet URL when a numeric sheet id is available."""
        if sheet_id is None:
            return ""
        return f"{self.base_url}/sheets/{sheet_id}"

    async def _hydrate_source_sheet_sources(
        self, sources: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Fill in source text HTML for ref sources before sheet creation."""
        normalized_sources = prepare_source_sheet_sources(sources)
        ref_indices = [
            index for index, source in enumerate(normalized_sources) if source.get("ref")
        ]
        if not ref_indices:
            return normalized_sources

        ref_payloads = await asyncio.gather(
            *[
                self._get_sheet_source_text(normalized_sources[index]["ref"])
                for index in ref_indices
            ]
        )

        for index, ref_payload in zip(ref_indices, ref_payloads, strict=True):
            normalized_sources[index]["text"] = self._build_sheet_text_block(ref_payload)

        return normalized_sources

    async def _get_sheet_source_text(self, reference: str) -> dict[str, Any]:
        """Fetch the Hebrew and English of a ref for a sheet source.

        Without a ``version`` parameter /api/v3/texts returns only the primary (usually Hebrew)
        version, which left every sheet source's English as the "..." placeholder. Footnotes are
        stripped because a sheet source shows the text alone.
        """
        data = await self._get_json(
            f"api/v3/texts/{quote(reference)}",
            {"version": ["source", "english"], "return_format": "strip_only_footnotes"},
        )
        return self._optimize_text_response(data)

    def _build_sheet_text_block(self, payload: dict[str, Any]) -> dict[str, str]:
        """Convert a get_text response into the bilingual HTML saved on sheets."""
        english_text = self._extract_sheet_language_text(payload, "en")
        hebrew_text = self._extract_sheet_language_text(payload, "he")
        return {
            "en": self._render_sheet_html(english_text),
            "he": self._render_sheet_html(hebrew_text),
        }

    def _extract_sheet_language_text(self, payload: dict[str, Any], language: str) -> Any:
        """Pick the best available language payload from get_text output."""
        language_matches = {
            "en": ("english",),
            "he": ("hebrew", "source"),
        }

        versions = payload.get("versions")
        if isinstance(versions, list):
            for version in versions:
                language_name = str(version.get("languageFamilyName", "")).casefold()
                if any(match in language_name for match in language_matches[language]):
                    return version.get("text")

        return payload.get("text") if language == "en" else payload.get("he")

    def _render_sheet_html(self, text_value: Any) -> str:
        """Render text data from /api/v3/texts into simple sheet-safe HTML."""
        segments = self._flatten_text_segments(text_value)
        if not segments:
            return "..."

        rendered_segments = [self._normalize_sheet_segment_html(segment) for segment in segments]
        joined_segments = " ".join(segment for segment in rendered_segments if segment).strip()
        return f"<p>{joined_segments}</p>" if joined_segments else "..."

    def _flatten_text_segments(self, value: Any) -> list[str]:
        """Flatten nested arrays returned by /texts into a linear list of strings."""
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        if isinstance(value, list):
            flattened: list[str] = []
            for item in value:
                flattened.extend(self._flatten_text_segments(item))
            return flattened
        if isinstance(value, dict):
            flattened: list[str] = []
            for key in ("text", "he", "en"):
                if key in value:
                    flattened.extend(self._flatten_text_segments(value[key]))
            return flattened
        return [str(value)]

    @staticmethod
    def _normalize_sheet_segment_html(segment: str) -> str:
        """Preserve trusted HTML segments when present; otherwise escape text."""
        stripped_segment = segment.strip()
        if not stripped_segment:
            return ""
        if re.search(r"<[^>]+>", stripped_segment):
            return stripped_segment
        return html.escape(stripped_segment)

    def _require_user_session(self, operation: str = "this action") -> tuple[str, str]:
        """Return authenticated user session context required by private user endpoints."""
        if not self._user_id or not self._session_token:
            raise ValueError(
                f"{operation} requires authenticated user context with a retained session token"
            )
        return self._user_id, self._session_token

    def _filter_user_source_sheets(
        self, sheets: list[dict[str, Any]], query: str | None
    ) -> list[dict[str, Any]]:
        """Return compact source sheet records, optionally ranked by query match."""
        optimized = [
            self._optimize_user_source_sheet(sheet) for sheet in sheets if isinstance(sheet, dict)
        ]
        if not query:
            return optimized

        normalized_query = query.casefold().strip()
        if not normalized_query:
            return optimized

        terms = [term for term in re.split(r"\s+", normalized_query) if term]
        scored_results: list[tuple[int, int, dict[str, Any]]] = []

        for index, sheet in enumerate(optimized):
            searchable_fields = {
                "title": sheet.get("title", ""),
                "summary": sheet.get("summary", ""),
                "tags": " ".join(sheet.get("tags", [])),
                "topics": " ".join(
                    filter(
                        None,
                        [
                            value
                            for topic in sheet.get("topics", [])
                            for value in [
                                topic.get("asTyped", ""),
                                topic.get("slug", ""),
                                topic.get("he", ""),
                                topic.get("en", ""),
                            ]
                        ],
                    )
                ),
            }

            matched_fields = [
                field_name
                for field_name, value in searchable_fields.items()
                if self._matches_sheet_query(value, normalized_query, terms)
            ]
            if not matched_fields:
                continue

            title_text = searchable_fields["title"].casefold()
            score = len(matched_fields) + sum(
                1
                for term in terms
                if any(term in value.casefold() for value in searchable_fields.values())
            )
            if normalized_query in title_text:
                score += 3
            elif any(term in title_text for term in terms):
                score += 1

            enriched_sheet = {
                **sheet,
                "matched_fields": matched_fields,
            }
            scored_results.append((score, index, enriched_sheet))

        scored_results.sort(key=lambda item: (-item[0], item[1]))
        return [sheet for _, _, sheet in scored_results]

    def _optimize_user_source_sheet(self, sheet: dict[str, Any]) -> dict[str, Any]:
        """Keep the sheet fields that help the model identify a user's relevant source sheet."""
        topics = []
        for topic in sheet.get("topics", []):
            if isinstance(topic, dict):
                topics.append(
                    {
                        "asTyped": topic.get("asTyped", ""),
                        "slug": topic.get("slug", ""),
                        "he": topic.get("he", ""),
                        "en": topic.get("en", ""),
                    }
                )

        return {
            "id": sheet.get("id"),
            "title": sheet.get("title", ""),
            "summary": sheet.get("summary", ""),
            "status": sheet.get("status", ""),
            "sheetUrl": sheet.get("sheetUrl", ""),
            "modified": sheet.get("modified", ""),
            "created": sheet.get("created", ""),
            "published": sheet.get("published", ""),
            "views": sheet.get("views", 0),
            "tags": [tag for tag in sheet.get("tags", []) if isinstance(tag, str)],
            "topics": topics,
        }

    @staticmethod
    def _matches_sheet_query(value: str, normalized_query: str, terms: list[str]) -> bool:
        if not value:
            return False
        normalized_value = value.casefold()
        return normalized_query in normalized_value or any(
            term in normalized_value for term in terms
        )

    @staticmethod
    def _normalize_sheet_limit(limit: Any) -> int:
        try:
            parsed_limit = int(limit)
        except (TypeError, ValueError):
            parsed_limit = 10
        return max(1, min(parsed_limit, 25))

    @staticmethod
    def _strip_sheet_html(value: Any) -> str:
        if not isinstance(value, str):
            return ""
        text = re.sub(r"<[^>]+>", " ", value)
        return re.sub(r"\s+", " ", html.unescape(text)).strip()

    def _format_search_results(
        self,
        data: dict[str, Any],
        filter_used: list[str] | None = None,
        original_filters: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Format Elasticsearch hits into a compact list for Claude.

        If results came from a fallback (no filters), annotates each result
        so Claude knows the original filter was removed.
        """
        hits = data.get("hits", {}).get("hits", [])
        if not isinstance(hits, list):
            return []

        results = []
        for hit in hits:
            source = hit.get("_source", {})
            result = {"ref": source.get("ref", ""), "categories": source.get("categories", [])}

            if original_filters and not filter_used:
                result["original_filter"] = original_filters
                result["filter_correction"] = "Removed filters due to no results"

            # Extract text snippet
            text_snippet = ""
            highlight = hit.get("highlight", {})
            for highlights in highlight.values():
                if isinstance(highlights, list) and highlights:
                    text_snippet = " [...] ".join(highlights)
                    break

            if not text_snippet:
                for field_name in ["naive_lemmatizer", "exact"]:
                    content = source.get(field_name)
                    if isinstance(content, str) and content:
                        text_snippet = content[:300] + ("..." if len(content) > 300 else "")
                        break

            result["text_snippet"] = text_snippet
            results.append(result)

        return results
