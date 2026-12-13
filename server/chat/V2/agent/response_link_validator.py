"""Deterministic validation for links in final assistant responses."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx

from .sefaria_client import SefariaClient

logger = logging.getLogger(__name__)

# Single-segment Sefaria paths that are app pages, not text refs.
APP_ROUTES = frozenset(
    {
        "about",
        "calendars",
        "collections",
        "community",
        "donate",
        "explore",
        "help",
        "learn",
        "mobile",
        "new-additions",
        "notifications",
        "profile",
        "register",
        "search",
        "settings",
        "sheets",
        "texts",
        "topics",
        "translations",
        "updates",
        "visualizations",
        "login",
        "logout",
        "saved",
        "history",
        "team",
        "jobs",
        "digital-humanities",
        "educators",
        "products",
        "ways-to-give",
        "remote-learning",
    }
)
# Statuses that mean "this is not a ref"; every other failure is an upstream fault.
DEFINITIVE_REJECT_STATUSES = frozenset({400, 404, 422})
LOOKUP_ATTEMPTS = 2
LOOKUP_CONCURRENCY = 8


class UpstreamLookupError(Exception):
    """The Sefaria API could not answer (transport, 5xx, decode); the ref is unverified."""


SEFARIA_HOST_RE = re.compile(r"(^|\.)sefaria\.org(\.il)?$", re.IGNORECASE)
# Every pattern below runs in linear time: link text cannot contain brackets and each
# repeat is bounded, so input like "[" * 100_000 fails fast at every position instead
# of rescanning the rest of the text (the old pattern took seconds on it).
INLINE_LINK_RE = re.compile(
    r"(!?)\[[^\[\]\n]{0,2000}\]\(\s*<?([^\s()<>]{1,2000})>?(?:\s+(?:\"[^\"\n]{0,500}\"|'[^'\n]{0,500}'))?\s*\)"
)
AUTOLINK_RE = re.compile(r"<(https?://[^\s<>]{1,2000})>")
REFERENCE_DEFINITION_RE = re.compile(
    r"^ {0,3}\[[^\[\]\n]{1,999}\]:[ \t]*<?([^\s<>]{1,2000})>?", re.MULTILINE
)
BARE_URL_RE = re.compile(r"(?<![\w(<\"'=/])https?://[^\s<>()\"'\]]{1,2000}")


@dataclass(frozen=True)
class LinkValidationIssue:
    href: str
    reason: str


@dataclass(frozen=True)
class LinkValidationResult:
    issues: list[LinkValidationIssue]
    # Hrefs whose lookup failed upstream after a retry: let through, not rejected.
    unverified: list[str] = field(default_factory=list)
    checked: int = 0

    @property
    def grounded(self) -> bool:
        """True when every ref link was positively verified against the API."""
        return not self.issues and not self.unverified

    def trace_summary(self) -> dict[str, Any]:
        return {
            "link_grounded": self.grounded,
            "link_checked_count": self.checked,
            "link_rejected_hrefs": [i.href for i in self.issues],
            "link_unverified_hrefs": list(self.unverified),
        }

    @property
    def is_valid(self) -> bool:
        return not self.issues


class _AnchorHrefParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        for name, value in attrs:
            if name.lower() == "href" and value:
                self.hrefs.append(value)


def extract_hrefs(response_text: str, *, all_forms: bool = False) -> list[str]:
    """Extract hrefs from HTML anchors and markdown links, preserving order.

    By default this reads what the hosted widget renders as links: HTML anchors and
    inline markdown links. ``all_forms`` adds what other markdown renderers turn into
    links or loads (images, autolinks, reference definitions, bare URLs), for callers
    whose output we do not render ourselves.
    """
    text = response_text or ""
    parser = _AnchorHrefParser()
    parser.feed(text)
    hrefs = parser.hrefs[:]
    hrefs.extend(m.group(2) for m in INLINE_LINK_RE.finditer(text) if all_forms or not m.group(1))
    if all_forms:
        hrefs.extend(m.group(1) for m in AUTOLINK_RE.finditer(text))
        hrefs.extend(m.group(1) for m in REFERENCE_DEFINITION_RE.finditer(text))
        hrefs.extend(m.group(0).rstrip(".,;:!?") for m in BARE_URL_RE.finditer(text))

    seen: set[str] = set()
    unique: list[str] = []
    for href in hrefs:
        href = href.strip()
        if href and href not in seen:
            seen.add(href)
            unique.append(href)
    return unique


def is_sefaria_hostname(hostname: str) -> bool:
    return bool(SEFARIA_HOST_RE.search(hostname.strip().lower()))


def sefaria_text_ref_from_href(href: str) -> tuple[str | None, str | None]:
    """Return (tref, issue). issue is non-None when the href should be rejected."""
    parsed = urlsplit(href)

    if parsed.scheme and parsed.scheme not in {"http", "https"}:
        return None, f"Unsupported URL scheme: {parsed.scheme}"

    if parsed.netloc and not is_sefaria_hostname(parsed.hostname or ""):
        return None, "External, non-Sefaria URL"

    if not parsed.netloc and parsed.path and not parsed.path.startswith("/"):
        # Bare relative paths are ambiguous in the hosted widget. Let the model
        # use absolute Sefaria URLs or root-relative Sefaria paths.
        return None, "Relative link is not an absolute or root-relative Sefaria URL"

    path = unquote(parsed.path or "").lstrip("/")
    if not path:
        return None, None

    # Sefaria text refs live in a single path segment, e.g. /Genesis.1.1.
    # Multi-segment Sefaria paths are product pages/routes such as
    # /topics/shabbat or /sheets/123, so they are allowed but not ref-validated.
    if "/" in path:
        return None, None

    if path.lower() in APP_ROUTES:
        return None, None

    return path, None


class ResponseLinkValidator:
    """Validates response links before a final response is shown to users."""

    def __init__(self, client: SefariaClient):
        self.client = client

    async def validate_response(self, response_text: str) -> LinkValidationResult:
        return await self.validate_hrefs(extract_hrefs(response_text))

    async def validate_hrefs(self, hrefs: list[str]) -> LinkValidationResult:
        issues: dict[int, LinkValidationIssue] = {}
        unverified: dict[int, str] = {}
        to_check: list[tuple[int, str, str]] = []
        for index, href in enumerate(hrefs):
            tref, issue = sefaria_text_ref_from_href(href)
            if issue:
                issues[index] = LinkValidationIssue(href=href, reason=issue)
            elif tref:
                to_check.append((index, href, tref))

        semaphore = asyncio.Semaphore(LOOKUP_CONCURRENCY)

        async def check(index: int, href: str, tref: str) -> None:
            async with semaphore:
                try:
                    ref_data = await self._lookup(tref)
                except UpstreamLookupError as exc:
                    logger.warning("Link validation unverified for %s: %s", href, exc)
                    unverified[index] = href
                    return
            if not ref_data:
                issues[index] = LinkValidationIssue(href=href, reason="Invalid Sefaria text ref")

        await asyncio.gather(*(check(*item) for item in to_check))
        return LinkValidationResult(
            issues=[issues[i] for i in sorted(issues)],
            unverified=[unverified[i] for i in sorted(unverified)],
            checked=len(to_check),
        )

    async def _lookup(self, tref: str) -> dict[str, Any] | None:
        """Resolve a ref, retrying a transient fault once; raise UpstreamLookupError if it stays down.

        A timeout or a 429 is not retried: a second immediate try would only double the wait
        or add load on a service that asked for less, so the ref is left unverified.
        """
        last_exc: Exception | None = None
        for _ in range(LOOKUP_ATTEMPTS):
            try:
                return await self.client.strict_resolve_ref(tref)
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status in DEFINITIVE_REJECT_STATUSES:
                    return None
                last_exc = exc
                if status == 429:
                    break
            except httpx.TimeoutException as exc:
                last_exc = exc
                break
            # Transport faults, plus ValueError (JSON and Unicode decode errors) and InvalidURL.
            except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
                last_exc = exc
        raise UpstreamLookupError(str(last_exc)) from last_exc


class _AnchorUnlinker(HTMLParser):
    """Finds the spans of the <a> tags to drop, reading anchors the way extract_hrefs does."""

    def __init__(self, text: str, hrefs: set[str] | None) -> None:
        super().__init__(convert_charrefs=False)
        self.text = text
        self.hrefs = hrefs  # None: drop every anchor
        self.line_starts = [0]
        for line in text.split("\n")[:-1]:
            self.line_starts.append(self.line_starts[-1] + len(line) + 1)
        self.spans: list[tuple[int, int]] = []
        self._open: list[bool] = []

    def _offset(self) -> int:
        line, column = self.getpos()
        return self.line_starts[line - 1] + column

    def _drops(self, attrs: list[tuple[str, str | None]]) -> bool:
        if self.hrefs is None:
            return True
        return any(
            name.lower() == "href" and value and value.strip() in self.hrefs
            for name, value in attrs
        )

    def _drop_start_tag(self) -> None:
        start = self._offset()
        self.spans.append((start, start + len(self.get_starttag_text() or "")))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        drop = self._drops(attrs)
        self._open.append(drop)
        if drop:
            self._drop_start_tag()

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "a" and self._drops(attrs):
            self._drop_start_tag()

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() != "a" or not self._open or not self._open.pop():
            return
        start = self._offset()
        end = self.text.find(">", start)
        self.spans.append((start, end + 1 if end != -1 else len(self.text)))


def unlink_anchors(text: str, hrefs: list[str] | None = None) -> str:
    """Remove the <a> tags that link to ``hrefs`` (every anchor if None), keeping their text.

    Anchors are found by the same HTMLParser extract_hrefs reads them with, so an anchor
    the regex in strip_links misses (an unclosed one, a '>' inside an attribute, nested
    tags) is still found.
    """
    unlinker = _AnchorUnlinker(text, None if hrefs is None else {h.strip() for h in hrefs})
    unlinker.feed(text)
    unlinker.close()
    out: list[str] = []
    cursor = 0
    for start, end in sorted(unlinker.spans):
        out.append(text[cursor:start])
        cursor = max(cursor, end)
    out.append(text[cursor:])
    return "".join(out)


def strip_links(text: str, hrefs: list[str]) -> str:
    """Turn the links to ``hrefs`` into plain text, leaving the rest of ``text`` as is.

    Markdown links are matched by INLINE_LINK_RE, the pattern extract_hrefs reads them
    with; HTML anchors are found by the HTML parser, so an unclosed anchor ends where the
    parser says it does and cannot swallow a later anchor.
    """
    bad = {href.strip() for href in hrefs}
    if not bad:
        return text

    def unlink_markdown(match: re.Match[str]) -> str:
        if match.group(1) or match.group(2).strip() not in bad:
            return match.group(0)
        whole = match.group(0)
        return whole[whole.index("[") + 1 : whole.index("]")]

    return unlink_anchors(INLINE_LINK_RE.sub(unlink_markdown, text), list(bad))


def format_link_validation_issues(issues: list[LinkValidationIssue]) -> str:
    return "\n".join(f"- {issue.href}: {issue.reason}" for issue in issues)


def normalize_validation_result(item: str, ref_data: dict[str, Any] | None) -> dict[str, Any]:
    if not ref_data:
        return {"input": item, "is_valid": False}
    return {
        "input": item,
        "is_valid": True,
        "normalized": ref_data.get("en") or ref_data.get("normalized", ""),
        "hebrew": ref_data.get("he") or ref_data.get("hebrew", ""),
        "url_ref": ref_data.get("url_ref", ""),
    }
