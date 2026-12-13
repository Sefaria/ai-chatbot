import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from chat.V2.agent.response_link_validator import (
    ResponseLinkValidator,
    extract_hrefs,
    sefaria_text_ref_from_href,
)


def test_extract_hrefs_from_html_and_markdown():
    response = (
        '<a href="https://www.sefaria.org/Genesis.1.1">Genesis</a> '
        "[Nahum](https://www.sefaria.org/Nahum.2)"
    )
    assert extract_hrefs(response) == [
        "https://www.sefaria.org/Genesis.1.1",
        "https://www.sefaria.org/Nahum.2",
    ]


def test_topic_links_are_not_ref_validated():
    tref, issue = sefaria_text_ref_from_href("https://www.sefaria.org/topics/shabbat")
    assert tref is None
    assert issue is None


def test_multi_segment_sefaria_links_are_not_ref_validated():
    tref, issue = sefaria_text_ref_from_href("https://www.sefaria.org/sheets/123")
    assert tref is None
    assert issue is None


def test_external_links_are_rejected():
    tref, issue = sefaria_text_ref_from_href("https://www.deadseascrolls.org.il/")
    assert tref is None
    assert issue == "External, non-Sefaria URL"


@pytest.mark.asyncio
async def test_valid_text_ref_link_passes():
    client = AsyncMock()
    client.strict_resolve_ref.return_value = {
        "is_ref": True,
        "url_ref": "Genesis.1.1",
        "en": "Genesis 1:1",
        "he": "בראשית א׳:א׳",
    }
    validator = ResponseLinkValidator(client)

    result = await validator.validate_response(
        '<a href="https://www.sefaria.org/Genesis.1.1">Genesis</a>'
    )

    assert result.is_valid is True
    client.strict_resolve_ref.assert_awaited_once_with("Genesis.1.1")


@pytest.mark.asyncio
async def test_invalid_text_ref_link_fails():
    client = AsyncMock()
    client.strict_resolve_ref.return_value = None
    validator = ResponseLinkValidator(client)

    result = await validator.validate_response(
        '<a href="https://www.sefaria.org/Not_A_Ref.1">Bad ref</a>'
    )

    assert result.is_valid is False
    assert result.issues[0].href == "https://www.sefaria.org/Not_A_Ref.1"
    assert result.issues[0].reason == "Invalid Sefaria text ref"


def _ok(tref):
    return {"is_ref": True, "url_ref": tref, "en": tref, "he": ""}


@pytest.mark.asyncio
async def test_lookup_error_is_retried_once_and_recovers():
    client = AsyncMock()
    client.strict_resolve_ref.side_effect = [httpx.ConnectError("boom"), _ok("Genesis.1.1")]
    result = await ResponseLinkValidator(client).validate_hrefs(
        ["https://www.sefaria.org/Genesis.1.1"]
    )
    assert result.is_valid and result.grounded
    assert client.strict_resolve_ref.await_count == 2


@pytest.mark.asyncio
async def test_persistent_upstream_error_fails_open_and_is_unverified():
    client = AsyncMock()
    client.strict_resolve_ref.side_effect = httpx.ConnectError("down")
    result = await ResponseLinkValidator(client).validate_hrefs(
        ["https://www.sefaria.org/Genesis.1.1"]
    )
    assert result.is_valid is True
    assert result.grounded is False
    assert result.unverified == ["https://www.sefaria.org/Genesis.1.1"]
    assert client.strict_resolve_ref.await_count == 2


@pytest.mark.asyncio
async def test_5xx_is_upstream_but_404_is_invalid():
    def status_error(code):
        request = httpx.Request("GET", "https://x")
        response = httpx.Response(code, request=request)
        return httpx.HTTPStatusError("e", request=request, response=response)

    client = AsyncMock()
    client.strict_resolve_ref.side_effect = status_error(503)
    result = await ResponseLinkValidator(client).validate_hrefs(["/Genesis.1.1"])
    assert result.is_valid and result.unverified == ["/Genesis.1.1"]

    client.strict_resolve_ref.side_effect = status_error(404)
    result = await ResponseLinkValidator(client).validate_hrefs(["/Nope.1"])
    assert [i.href for i in result.issues] == ["/Nope.1"]


@pytest.mark.parametrize("path", ["/texts", "/community", "/calendars", "/collections"])
def test_app_routes_are_not_ref_validated(path):
    assert sefaria_text_ref_from_href(f"https://www.sefaria.org{path}") == (None, None)


@pytest.mark.asyncio
async def test_hrefs_validated_concurrently_and_order_preserved():
    running = 0
    peak = 0

    async def slow(tref):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.02)
        running -= 1
        return None if tref.startswith("Bad") else _ok(tref)

    client = AsyncMock()
    client.strict_resolve_ref.side_effect = slow
    hrefs = ["/Bad.1", "/Genesis.1.1", "/Exodus.1.1", "/Bad.2"]
    result = await ResponseLinkValidator(client).validate_hrefs(hrefs)
    assert peak > 1
    assert [i.href for i in result.issues] == ["/Bad.1", "/Bad.2"]
    summary = result.trace_summary()
    assert summary["link_grounded"] is False
    assert summary["link_rejected_hrefs"] == ["/Bad.1", "/Bad.2"]
    assert summary["link_checked_count"] == 4


@pytest.mark.asyncio
async def test_programming_error_in_lookup_propagates_instead_of_passing_unverified():
    client = AsyncMock()
    client.strict_resolve_ref.side_effect = AttributeError("bad refactor")
    validator = ResponseLinkValidator(client)

    with pytest.raises(AttributeError):
        await validator.validate_response('<a href="https://www.sefaria.org/Genesis.1.1">x</a>')


@pytest.mark.asyncio
async def test_transport_error_after_retry_is_unverified_not_rejected():
    client = AsyncMock()
    client.strict_resolve_ref.side_effect = httpx.ConnectError("down")
    validator = ResponseLinkValidator(client)

    result = await validator.validate_response(
        '<a href="https://www.sefaria.org/Genesis.1.1">x</a>'
    )

    assert result.issues == []
    assert result.unverified == ["https://www.sefaria.org/Genesis.1.1"]


def _status_error(code):
    request = httpx.Request("GET", "https://x")
    return httpx.HTTPStatusError(
        "e", request=request, response=httpx.Response(code, request=request)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc",
    [
        ValueError("bad json"),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
        httpx.InvalidURL("bad url"),
    ],
)
async def test_decode_and_invalid_url_errors_are_unverified_not_a_crash(exc):
    client = AsyncMock()
    client.strict_resolve_ref.side_effect = exc
    result = await ResponseLinkValidator(client).validate_hrefs(["/Genesis.1.1"])
    assert result.is_valid and result.unverified == ["/Genesis.1.1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("exc", [httpx.ReadTimeout("slow"), _status_error(429)])
async def test_timeout_and_429_are_unverified_without_an_immediate_retry(exc):
    client = AsyncMock()
    client.strict_resolve_ref.side_effect = exc
    result = await ResponseLinkValidator(client).validate_hrefs(["/Genesis.1.1"])
    assert result.unverified == ["/Genesis.1.1"]
    assert client.strict_resolve_ref.await_count == 1
