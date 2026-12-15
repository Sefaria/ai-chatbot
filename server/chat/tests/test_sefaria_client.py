"""Tests for SefariaClient - API calls and parameter handling."""

import json
import os
from unittest.mock import AsyncMock, Mock, patch

import pytest

from chat.V2.agent.sefaria_client import DEFAULT_SEFARIA_BASE_URL, SefariaClient


@pytest.fixture
def client():
    """Create a SefariaClient instance."""
    return SefariaClient(base_url="https://www.sefaria.org")


@pytest.fixture
def mock_http_response():
    """Create a mock HTTP response."""
    mock_response = Mock()
    mock_response.json = Mock(return_value={})
    mock_response.raise_for_status = Mock()
    return mock_response


@pytest.fixture
def mock_http_client(mock_http_response):
    """Create a mock HTTP client."""
    mock_client = AsyncMock()
    mock_client.get = AsyncMock(return_value=mock_http_response)
    mock_client.post = AsyncMock(return_value=mock_http_response)
    return mock_client


class TestSefariaClientInit:
    """Test SefariaClient initialization."""

    def test_default_base_url(self):
        with patch.dict(
            os.environ,
            {
                "SEFARIA_API_BASE_URL": "",
            },
        ):
            client = SefariaClient()
        assert client.base_url == "https://www.sefaria.org"
        assert client.base_url == DEFAULT_SEFARIA_BASE_URL

    def test_env_base_url(self):
        with patch.dict(
            os.environ,
            {
                "SEFARIA_API_BASE_URL": "https://www.personalization.cauldron.sefaria.org",
            },
        ):
            client = SefariaClient()

        assert client.base_url == "https://www.personalization.cauldron.sefaria.org"

    def test_custom_base_url(self):
        client = SefariaClient(base_url="https://custom.sefaria.org/")
        assert client.base_url == "https://custom.sefaria.org"  # trailing slash stripped

    def test_default_timeout(self):
        client = SefariaClient()
        assert client.timeout == 30.0

    def test_custom_timeout(self):
        client = SefariaClient(timeout=60.0)
        assert client.timeout == 60.0


class TestGetTextVersionLanguage:
    """Test get_text parameter handling."""

    @pytest.mark.asyncio
    async def test_omits_version_param(self, client, mock_http_client):
        """get_text should not include a version param in the URL."""
        mock_http_client.get.return_value.json = AsyncMock(
            return_value={"versions": [], "available_versions": []}
        )

        with patch.object(client, "_get_client", return_value=mock_http_client):
            await client.get_text("Genesis 1:1")

            call_args = mock_http_client.get.call_args
            url = call_args[0][0]

            assert "version=" not in url


class TestGetTextReferenceEncoding:
    """Test reference encoding in get_text."""

    @pytest.mark.asyncio
    async def test_encodes_space_in_reference(self, client, mock_http_client):
        """References with spaces should be URL encoded."""
        mock_http_client.get.return_value.json = AsyncMock(
            return_value={"versions": [], "available_versions": []}
        )

        with patch.object(client, "_get_client", return_value=mock_http_client):
            await client.get_text("Genesis 1:1")

            call_args = mock_http_client.get.call_args
            url = call_args[0][0]

            # Space should be encoded as %20
            assert "Genesis%201%3A1" in url or "Genesis+1" in url

    @pytest.mark.asyncio
    async def test_encodes_hebrew_reference(self, client, mock_http_client):
        """Hebrew references should be URL encoded."""
        mock_http_client.get.return_value.json = AsyncMock(
            return_value={"versions": [], "available_versions": []}
        )

        with patch.object(client, "_get_client", return_value=mock_http_client):
            await client.get_text("בראשית א:א")

            call_args = mock_http_client.get.call_args
            url = call_args[0][0]

            # Hebrew characters should be percent-encoded
            assert "api/v3/texts/" in url
            assert "בראשית" not in url  # Should be encoded


class TestNoUnexposedLegacyClientMethods:
    """Client methods without an agent tool route are removed, not kept as dead code."""

    @pytest.mark.parametrize(
        "method_name",
        [
            "get_author_indexes",
            "get_text_or_category_shape",
            "get_text_catalogue_info",
        ],
    )
    def test_legacy_method_is_not_defined(self, method_name):
        assert not hasattr(SefariaClient, method_name)


class TestClarifySearchPathFilter:
    """Test clarify_search_path_filter parsing."""

    @pytest.mark.asyncio
    async def test_parses_json_string_response_without_embedded_quotes(self, client):
        class MockResponse:
            status_code = 200

            def json(self):
                return "Chasidut/Breslov/Likutei Moharan"

        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=MockResponse())

        with patch.object(client, "_get_client", return_value=mock_client):
            result = await client.clarify_search_path_filter("Likutei Moharan")

        assert result == "Chasidut/Breslov/Likutei Moharan"


class TestOptimizeTextResponse:
    """Test _optimize_text_response method."""

    def test_keeps_essential_fields(self, client):
        data = {
            "ref": "Genesis 1:1",
            "versions": [{"text": "In the beginning", "versionTitle": "JPS"}],
            "available_versions": [{"versionTitle": "JPS"}],
            "extra_field": "should be removed",
            "another_extra": 123,
        }

        result = client._optimize_text_response(data)

        assert "ref" in result
        assert "versions" in result
        assert "available_versions" not in result
        assert "extra_field" not in result
        assert "another_extra" not in result

    def test_handles_non_dict_input(self, client):
        result = client._optimize_text_response("not a dict")
        assert result == "not a dict"

    def test_optimizes_versions_array(self, client):
        data = {
            "versions": [
                {
                    "text": "In the beginning",
                    "versionTitle": "JPS",
                    "languageFamilyName": "english",
                    "versionSource": "http://example.com",
                    "extra": "removed",
                }
            ]
        }

        result = client._optimize_text_response(data)

        assert len(result["versions"]) == 1
        version = result["versions"][0]
        assert version["text"] == "In the beginning"
        assert version["versionTitle"] == "JPS"
        assert "extra" not in version


class TestOptimizeLinksResponse:
    """Test _optimize_links_response method."""

    def test_keeps_essential_link_fields(self, client):
        data = [
            {
                "ref": "Rashi on Genesis 1:1",
                "sourceRef": "Genesis 1:1",
                "anchorText": "In the beginning",
                "type": "commentary",
                "category": "Commentary",
                "extra": "removed",
            }
        ]

        result = client._optimize_links_response(data)

        assert len(result) == 1
        link = result[0]
        assert link["ref"] == "Rashi on Genesis 1:1"
        assert "extra" not in link

    def test_truncates_long_text(self, client):
        long_text = "x" * 600
        data = [{"ref": "test", "text": long_text}]

        result = client._optimize_links_response(data)

        assert len(result[0]["text"]) <= 503  # 500 + "..."

    def test_handles_non_list_input(self, client):
        result = client._optimize_links_response({"not": "a list"})
        assert result == {"not": "a list"}


class TestSemanticSearch:
    """Test semantic_search error handling."""

    @pytest.mark.asyncio
    async def test_returns_unavailable_message_on_404(self, client):
        """When endpoint returns 404, should return a helpful message, not raise."""
        import httpx

        # Create a proper mock request and response for httpx error
        mock_request = httpx.Request("POST", "https://www.sefaria.org/api/knn-search")
        mock_response = httpx.Response(404, request=mock_request)

        mock_client = AsyncMock()
        mock_client.post = AsyncMock(
            side_effect=httpx.HTTPStatusError(
                "Not Found", request=mock_request, response=mock_response
            )
        )

        with patch.object(client, "_get_client", return_value=mock_client):
            result = await client.semantic_search("test query")

        assert "unavailable" in result.get("error", "").lower()
        assert "specific_keyword_search" in result.get("suggestion", "").lower()

    @pytest.mark.asyncio
    async def test_returns_results_on_success(self, client):
        """When endpoint succeeds, should return the results."""
        expected_results = {"results": [{"ref": "Genesis 1:1"}]}

        # Create a simple mock response with sync methods (not coroutines)
        class MockResponse:
            def raise_for_status(self):
                pass  # No error

            def json(self):
                return expected_results

        mock_client = AsyncMock()
        mock_client.post = AsyncMock(return_value=MockResponse())

        with patch.object(client, "_get_client", return_value=mock_client):
            result = await client.semantic_search("test query")

        assert result == expected_results

    @staticmethod
    def _status_error(code):
        import httpx

        req = httpx.Request("POST", "https://www.sefaria.org/api/knn-search")
        return httpx.HTTPStatusError(
            "boom", request=req, response=httpx.Response(code, request=req)
        )

    @staticmethod
    def _ok(payload):
        class R:
            def raise_for_status(self):
                pass

            def json(self):
                return payload

        return R()

    @pytest.mark.asyncio
    async def test_linked_refs_can_be_turned_off(self, client):
        mock_client = AsyncMock()
        mock_client.post = AsyncMock(return_value=self._ok({"results": []}))
        with patch.object(client, "_get_client", return_value=mock_client):
            await client.semantic_search("q", include_linked_refs=False)
            await client.semantic_search("q")
        first, second = (c.kwargs["json"] for c in mock_client.post.await_args_list)
        assert first["include_linked_refs"] is False
        assert second["include_linked_refs"] is True

    @pytest.mark.asyncio
    async def test_retries_once_on_5xx_then_succeeds(self, client):
        expected = {"results": [{"ref": "Genesis 1:1"}]}
        mock_client = AsyncMock()
        mock_client.post = AsyncMock(side_effect=[self._status_error(503), self._ok(expected)])
        with patch.object(client, "_get_client", return_value=mock_client):
            result = await client.semantic_search("q")
        assert result == expected
        assert mock_client.post.await_count == 2

    @pytest.mark.asyncio
    async def test_timeout_goes_straight_to_keyword_without_knn_retry(self, client):
        import httpx

        mock_client = AsyncMock()
        mock_client.post = AsyncMock(side_effect=httpx.ReadTimeout("slow"))
        keyword = [{"ref": "Genesis 1:1"}]
        with (
            patch.object(client, "_get_client", return_value=mock_client),
            patch.object(client, "text_search", AsyncMock(return_value=keyword)) as ts,
        ):
            result = await client.semantic_search("q", limit=5)
        assert mock_client.post.await_count == 1
        ts.assert_awaited_once_with("q", size=5)
        assert result == {"fallback": "keyword_search", "results": keyword}

    @pytest.mark.asyncio
    async def test_504_goes_straight_to_keyword_without_knn_retry(self, client):
        mock_client = AsyncMock()
        mock_client.post = AsyncMock(side_effect=self._status_error(504))
        keyword = [{"ref": "Genesis 1:1"}]
        with (
            patch.object(client, "_get_client", return_value=mock_client),
            patch.object(client, "text_search", AsyncMock(return_value=keyword)),
        ):
            result = await client.semantic_search("q")
        assert mock_client.post.await_count == 1
        assert result["fallback"] == "keyword_search"

    @pytest.mark.asyncio
    async def test_connect_error_retries_once_then_succeeds(self, client):
        import httpx

        expected = {"results": []}
        mock_client = AsyncMock()
        mock_client.post = AsyncMock(side_effect=[httpx.ConnectError("x"), self._ok(expected)])
        with patch.object(client, "_get_client", return_value=mock_client):
            assert await client.semantic_search("q") == expected
        assert mock_client.post.await_count == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize("exc_name", ["ReadError", "RemoteProtocolError"])
    async def test_dropped_connection_retries_once_then_succeeds(self, client, exc_name):
        import httpx

        expected = {"results": []}
        mock_client = AsyncMock()
        mock_client.post = AsyncMock(
            side_effect=[getattr(httpx, exc_name)("x"), self._ok(expected)]
        )
        with patch.object(client, "_get_client", return_value=mock_client):
            assert await client.semantic_search("q") == expected
        assert mock_client.post.await_count == 2

    @pytest.mark.asyncio
    async def test_knn_request_uses_short_timeout_setting(self, client, settings):
        settings.SEMANTIC_SEARCH_TIMEOUT_S = 3
        mock_client = AsyncMock()
        mock_client.post = AsyncMock(return_value=self._ok({"results": []}))
        with patch.object(client, "_get_client", return_value=mock_client):
            await client.semantic_search("q")
        assert mock_client.post.await_args.kwargs["timeout"] == 3.0

    @pytest.mark.asyncio
    async def test_knn_timeout_defaults_to_8_seconds(self, client, settings):
        del settings.SEMANTIC_SEARCH_TIMEOUT_S
        mock_client = AsyncMock()
        mock_client.post = AsyncMock(return_value=self._ok({"results": []}))
        with patch.object(client, "_get_client", return_value=mock_client):
            await client.semantic_search("q")
        assert mock_client.post.await_args.kwargs["timeout"] == 8.0

    @pytest.mark.asyncio
    async def test_4xx_other_than_404_is_not_retried(self, client):
        import httpx

        mock_client = AsyncMock()
        mock_client.post = AsyncMock(side_effect=self._status_error(400))
        with patch.object(client, "_get_client", return_value=mock_client):
            with pytest.raises(httpx.HTTPStatusError):
                await client.semantic_search("q")
        assert mock_client.post.await_count == 1

    @pytest.mark.asyncio
    async def test_raises_original_error_when_keyword_fallback_also_fails(self, client):
        import httpx

        mock_client = AsyncMock()
        mock_client.post = AsyncMock(side_effect=self._status_error(500))
        with (
            patch.object(client, "_get_client", return_value=mock_client),
            patch.object(client, "text_search", AsyncMock(side_effect=httpx.ConnectError("x"))),
        ):
            with pytest.raises(httpx.HTTPStatusError):
                await client.semantic_search("q")


class TestTextSearch:
    """Test text_search empty result handling."""

    @pytest.mark.asyncio
    async def test_returns_helpful_message_when_no_results(self, client):
        """When search returns no results, should return a helpful message."""

        # Create mock that returns empty hits
        class MockResponse:
            def raise_for_status(self):
                pass

            def json(self):
                return {"hits": {"hits": [], "total": {"value": 0}}}

        mock_client = AsyncMock()
        mock_client.post = AsyncMock(return_value=MockResponse())

        with patch.object(client, "_get_client", return_value=mock_client):
            result = await client.text_search("nonexistent query xyz123")

        # Should return a dict with no_results indicator and suggestion
        assert isinstance(result, dict)
        assert result.get("no_results") is True
        assert "suggestion" in result

    @pytest.mark.asyncio
    async def test_filtered_search_does_not_fallback_to_unfiltered_results(self, client):
        """Filtered searches should stay scoped and return no_results when empty."""

        class MockResponse:
            def raise_for_status(self):
                pass

            def json(self):
                return {"hits": {"hits": [], "total": {"value": 0}}}

        mock_client = AsyncMock()
        mock_client.post = AsyncMock(return_value=MockResponse())

        with patch.object(client, "_get_client", return_value=mock_client):
            result = await client.text_search("beginning", ["Tanakh/Torah/Genesis"])

        assert isinstance(result, dict)
        assert result.get("no_results") is True
        assert "within the requested book or filter scope" in result["suggestion"]
        assert "Tanakh/Torah/Genesis" in result["suggestion"]
        mock_client.post.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_returns_results_when_found(self, client):
        """When search finds results, should return the results list."""

        class MockResponse:
            def raise_for_status(self):
                pass

            def json(self):
                return {
                    "hits": {
                        "hits": [
                            {
                                "_source": {"ref": "Genesis 1:1", "categories": ["Torah"]},
                                "highlight": {"exact": ["In the beginning"]},
                            }
                        ],
                        "total": {"value": 1},
                    }
                }

        mock_client = AsyncMock()
        mock_client.post = AsyncMock(return_value=MockResponse())

        with patch.object(client, "_get_client", return_value=mock_client):
            result = await client.text_search("beginning")

        # Should return a list of results
        assert isinstance(result, list)
        assert len(result) == 1
        assert result[0]["ref"] == "Genesis 1:1"


class TestSearchUserSourceSheets:
    """Test authenticated source sheet search."""

    @pytest.mark.asyncio
    async def test_requires_authenticated_user_session(self, client):
        with pytest.raises(ValueError, match="requires authenticated user context"):
            await client.search_user_source_sheets("shabbat")

    @pytest.mark.asyncio
    async def test_calls_sheet_api_with_x_session_id(self, client):
        response = Mock()
        response.json.return_value = {
            "sheets": [
                {
                    "id": 702510,
                    "title": "Sabbath prohibitions",
                    "summary": "Theory about melacha",
                    "sheetUrl": "/sheets/702510",
                    "tags": ["Shabbat"],
                    "topics": [{"asTyped": "שבת", "slug": "shabbat", "he": "שבת", "en": "Shabbat"}],
                }
            ]
        }
        response.raise_for_status = Mock()
        mock_client = Mock()
        mock_client.get = AsyncMock(return_value=response)

        client.set_user_session("186013", "encrypted-token")

        with patch.object(client, "_get_client", return_value=mock_client):
            result = await client.search_user_source_sheets("prohibitions", limit=5)

        mock_client.get.assert_called_once()
        call_args = mock_client.get.call_args
        assert call_args.args[0] == f"{client.base_url}/api/sheets/user/186013/date/0/0"
        assert call_args.kwargs["headers"]["X-Session-ID"] == "encrypted-token"
        assert result["total_matches"] == 1
        assert result["sheets"][0]["matched_fields"] == ["title"]

    @pytest.mark.asyncio
    async def test_filters_across_title_summary_tags_and_topics(self, client):
        client.set_user_session("186013", "encrypted-token")
        sheets = [
            {
                "id": 1,
                "title": "Hilchot Shabbat",
                "summary": "A structured learning workflow",
                "sheetUrl": "/sheets/1",
                "tags": ["halacha"],
                "topics": [],
            },
            {
                "id": 2,
                "title": "Pesach Notes",
                "summary": "Festival prep",
                "sheetUrl": "/sheets/2",
                "tags": [],
                "topics": [{"asTyped": "Shabbat", "slug": "shabbat", "he": "שבת", "en": "Shabbat"}],
            },
        ]

        with patch.object(client, "_get_json", AsyncMock(return_value={"sheets": sheets})):
            result = await client.search_user_source_sheets("shabbat workflow", limit=10)

        assert result["total_matches"] == 2
        assert result["sheets"][0]["id"] == 1
        assert set(result["sheets"][0]["matched_fields"]) == {"title", "summary"}
        assert result["sheets"][1]["id"] == 2


class TestGetSourceSheet:
    """Test loading and normalizing a source sheet."""

    @pytest.mark.asyncio
    async def test_calls_sheet_endpoint_with_retained_session_token(self, client):
        response = Mock()
        response.json.return_value = {
            "_id": "696c836aad417adc76f0f9e6",
            "id": 702510,
            "status": "unlisted",
            "title": "מבחן",
            "sources": [
                {"outsideText": "<p>שלום וברכה</p>", "node": 2},
                {
                    "ref": "Genesis 3:1",
                    "heRef": "בראשית ג׳:א׳",
                    "text": {
                        "en": "<p><small>(1)</small> Now the serpent was here.</p>",
                        "he": "<p><small>(א)</small> וְהַנָּחָשׁ הָיָה עָרוּם.</p>",
                    },
                    "node": 10,
                },
            ],
        }
        response.raise_for_status = Mock()
        mock_client = Mock()
        mock_client.get = AsyncMock(return_value=response)

        client.set_user_session("186013", "encrypted-token")

        with patch.object(client, "_get_client", return_value=mock_client):
            result = await client.get_source_sheet(702510)

        mock_client.get.assert_called_once()
        call_args = mock_client.get.call_args
        assert call_args.args[0] == f"{client.base_url}/api/sheets/702510"
        assert call_args.kwargs["headers"]["X-Session-ID"] == "encrypted-token"
        assert result["title"] == "מבחן"
        assert result["source_count"] == 2
        assert result["sources"][0]["outsideText"] == "שלום וברכה"
        assert result["sources"][1]["ref"] == "Genesis 3:1"
        assert "Now the serpent was here." in result["sources"][1]["text"]["en"]

    @pytest.mark.asyncio
    async def test_works_without_retained_session_token(self, client):
        with patch.object(
            client,
            "_get_json",
            AsyncMock(return_value={"title": "Public Sheet", "status": "public", "sources": []}),
        ) as mock_get_json:
            result = await client.get_source_sheet(123)

        mock_get_json.assert_awaited_once_with(
            "api/sheets/123",
            headers={"Accept": "application/json"},
        )
        assert result["title"] == "Public Sheet"
        assert result["source_count"] == 0


class TestCreateSourceSheet:
    """Test creating authenticated source sheets."""

    @pytest.mark.asyncio
    async def test_requires_authenticated_user_session(self, client):
        with pytest.raises(ValueError, match="requires authenticated user context"):
            await client.create_source_sheet(
                "Bereshit",
                "A starter sheet",
                [{"outsideText": "<p>hi there</p>", "node": 1}],
            )

    @pytest.mark.asyncio
    async def test_hydrates_ref_sources_and_posts_form_payload(self, client):
        response = Mock()
        response.json.return_value = {
            "id": 715437,
            "status": "unlisted",
            "title": "Bereshit",
            "summary": "A starter sheet",
            "sources": [
                {"outsideText": "<p>hi there</p>", "node": 1},
                {"outsideText": "<p>this is text</p>", "node": 2},
                {
                    "ref": "Genesis 3:1",
                    "heRef": "בראשית ג׳:א׳",
                    "text": {
                        "en": "<p>Now the serpent was the shrewdest.</p>",
                        "he": "<p>וְהַנָּחָשׁ הָיָה עָרוּם.</p>",
                    },
                    "node": 3,
                },
            ],
        }
        response.raise_for_status = Mock()
        mock_client = Mock()
        mock_client.post = AsyncMock(return_value=response)

        client.set_user_session("186013", "encrypted-token")

        # /api/v3/texts returns the English only when asked for it with `version`.
        texts_response = {
            "versions": [
                {"languageFamilyName": "hebrew", "text": ["וְהַנָּחָשׁ הָיָה עָרוּם."]},
                {"languageFamilyName": "english", "text": ["Now the serpent was the shrewdest."]},
            ]
        }
        with patch.object(client, "_get_client", return_value=mock_client):
            with patch.object(
                client, "_get_json", AsyncMock(return_value=texts_response)
            ) as mock_get_json:
                result = await client.create_source_sheet(
                    "Bereshit",
                    "A starter sheet",
                    [
                        {"outsideText": "<p>hi there</p>", "node": 1},
                        {"outsideText": "<p>this is text</p>"},
                        {"ref": "Genesis 3:1", "heRef": "בראשית ג׳:א׳"},
                    ],
                )

        mock_get_json.assert_awaited_once_with(
            "api/v3/texts/Genesis%203%3A1",
            {"version": ["source", "english"], "return_format": "strip_only_footnotes"},
        )
        mock_client.post.assert_called_once()
        call_args = mock_client.post.call_args
        assert call_args.args[0] == f"{client.base_url}/api/sheets/"
        assert call_args.kwargs["headers"]["X-Session-ID"] == "encrypted-token"

        posted_payload = json.loads(call_args.kwargs["data"]["json"])
        assert posted_payload["title"] == "Bereshit"
        assert posted_payload["summary"] == "A starter sheet\n\nCreated with Claude."
        assert posted_payload["status"] == "unlisted"
        assert posted_payload["options"]["language"] == "bilingual"
        assert posted_payload["sources"][1]["node"] == 2
        assert posted_payload["sources"][2]["node"] == 3
        assert (
            posted_payload["sources"][2]["text"]["en"]
            == "<p>Now the serpent was the shrewdest.</p>"
        )
        assert posted_payload["sources"][2]["text"]["he"] == "<p>וְהַנָּחָשׁ הָיָה עָרוּם.</p>"
        assert posted_payload["nextNode"] == 4

        assert result["id"] == 715437
        assert result["sheetUrl"] == f"{client.base_url}/sheets/715437"
        assert result["source_count"] == 3
        assert result["sources"][2]["ref"] == "Genesis 3:1"


class TestSheetAttribution:
    def test_summary_ends_with_attribution_once(self):
        from chat.V2.agent.source_sheet_serializer import attributed_summary

        assert attributed_summary("") == "Created with Claude."
        assert attributed_summary("  Notes  ") == "Notes\n\nCreated with Claude."
        assert (
            attributed_summary("Notes\n\nCreated with Claude.") == "Notes\n\nCreated with Claude."
        )


class TestSearchInBook:
    """Test search_in_book scoped path resolution."""

    @pytest.mark.asyncio
    async def test_search_in_book_uses_unquoted_filter_path(self, client):
        with (
            patch.object(
                client,
                "clarify_search_path_filter",
                AsyncMock(return_value="Chasidut/Breslov/Likutei Moharan"),
            ),
            patch.object(
                client,
                "text_search",
                AsyncMock(return_value={"results": []}),
            ) as mock_text_search,
        ):
            await client.search_in_book("פרעה", "Likutei Moharan", 10)

        mock_text_search.assert_awaited_once_with("פרעה", ["Chasidut/Breslov/Likutei Moharan"], 10)


class TestResolveRef:
    """Test SefariaClient.resolve_ref via /api/ref."""

    @pytest.mark.asyncio
    async def test_resolve_ref_valid(self):
        client = SefariaClient()
        client._get_json = AsyncMock(
            return_value={
                "is_ref": True,
                "normalized": "Genesis 1:1",
                "hebrew": "בראשית א׳:א׳",
                "url_ref": "Genesis.1.1",
            }
        )
        result = await client.resolve_ref("Genesis 1:1")
        assert result == {
            "is_ref": True,
            "url_ref": "Genesis.1.1",
            "en": "Genesis 1:1",
            "he": "בראשית א׳:א׳",
        }

    @pytest.mark.asyncio
    async def test_resolve_ref_invalid_returns_none(self):
        client = SefariaClient()
        client._get_json = AsyncMock(return_value={"is_ref": False})
        assert await client.resolve_ref("not a ref") is None

    @pytest.mark.asyncio
    async def test_resolve_ref_error_uses_fallback(self):
        """When the API call fails, resolve_ref should fall back to local parsing."""
        import httpx

        client = SefariaClient()
        client._get_json = AsyncMock(side_effect=httpx.HTTPError("boom"))
        result = await client.resolve_ref("Genesis 1:1")
        assert result is not None
        assert result["is_ref"] is True
        assert result["url_ref"] == "Genesis.1.1"
        assert result["en"] == "Genesis 1:1"
        assert result["he"] == ""

    @pytest.mark.asyncio
    async def test_resolve_ref_api_result_takes_precedence_over_fallback(self):
        """When the API succeeds, its richer result is returned, not the fallback."""
        client = SefariaClient()
        client._get_json = AsyncMock(
            return_value={
                "is_ref": True,
                "normalized": "Genesis 1:1",
                "hebrew": "בראשית א׳:א׳",
                "url_ref": "Genesis.1.1",
            }
        )
        result = await client.resolve_ref("Genesis 1:1")
        # API provides Hebrew; fallback would return ""
        assert result["he"] == "בראשית א׳:א׳"

    @pytest.mark.asyncio
    async def test_resolve_ref_caches(self):
        client = SefariaClient()
        client._get_json = AsyncMock(
            return_value={
                "is_ref": True,
                "normalized": "Genesis 1:1",
                "hebrew": "x",
                "url_ref": "Genesis.1.1",
            }
        )
        await client.resolve_ref("Genesis 1:1")
        await client.resolve_ref("Genesis 1:1")
        assert client._get_json.call_count == 1

    @pytest.mark.asyncio
    async def test_resolve_ref_caches_fallback_result(self):
        """Fallback results are also cached so _fetch_ref is not called again."""
        import httpx

        client = SefariaClient()
        client._get_json = AsyncMock(side_effect=httpx.HTTPError("boom"))
        await client.resolve_ref("Genesis 1:1")
        await client.resolve_ref("Genesis 1:1")
        assert client._get_json.call_count == 1

    @pytest.mark.asyncio
    async def test_strict_resolve_ref_does_not_use_fallback(self):
        """Strict validation should not fabricate refs if /api/ref fails."""
        import httpx

        client = SefariaClient()
        client._get_json = AsyncMock(side_effect=httpx.HTTPError("boom"))
        with pytest.raises(httpx.HTTPError):
            await client.strict_resolve_ref("Genesis 1:1")

    @pytest.mark.asyncio
    async def test_validate_refs_returns_per_item_results(self):
        client = SefariaClient()
        client._get_json = AsyncMock(
            side_effect=[
                {
                    "is_ref": True,
                    "normalized": "Genesis 1:1",
                    "hebrew": "בראשית א׳:א׳",
                    "url_ref": "Genesis.1.1",
                },
                {"is_ref": False},
            ]
        )

        result = await client.validate_refs(["Genesis 1:1", "Not Ref"])

        assert result == [
            {
                "input": "Genesis 1:1",
                "is_valid": True,
                "normalized": "Genesis 1:1",
                "hebrew": "בראשית א׳:א׳",
                "url_ref": "Genesis.1.1",
            },
            {"input": "Not Ref", "is_valid": False},
        ]


class TestFallbackRef:
    """Unit tests for the _fallback_ref module-level helper."""

    def test_genesis_1_1(self):
        from chat.V2.agent.sefaria_client import _fallback_ref

        result = _fallback_ref("Genesis 1:1")
        assert result is not None
        assert result["is_ref"] is True
        assert result["url_ref"] == "Genesis.1.1"
        assert result["en"] == "Genesis 1:1"
        assert result["he"] == ""

    def test_dotted_input_berakhot_2a(self):
        """Dotted-form input like 'Berakhot.2a' should produce the expected url_ref and label."""
        from chat.V2.agent.sefaria_client import _fallback_ref

        result = _fallback_ref("Berakhot.2a")
        assert result is not None
        assert result["url_ref"] == "Berakhot.2a"
        # _fallback_ref_label: no whitespace, matches dotted RE → "Berakhot" + "2a" (no dots to replace)
        assert result["en"] == "Berakhot 2a"

    def test_mishnah_shabbat_7_2(self):
        from chat.V2.agent.sefaria_client import _fallback_ref

        result = _fallback_ref("Mishnah Shabbat 7:2")
        assert result is not None
        assert result["url_ref"] == "Mishnah_Shabbat.7.2"
        assert result["en"] == "Mishnah Shabbat 7:2"

    def test_non_ref_returns_none(self):
        from chat.V2.agent.sefaria_client import _fallback_ref

        assert _fallback_ref("hello world") is None

    def test_empty_string_returns_none(self):
        from chat.V2.agent.sefaria_client import _fallback_ref

        assert _fallback_ref("") is None


class TestUserAgent:
    """Every request to the Sefaria API self-identifies with a Sefaria User-Agent."""

    async def _issue_get_and_post(self, client):
        import functools

        import httpx

        from chat.V2.agent import sefaria_client as sefaria_client_module

        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={})

        real_async_client = httpx.AsyncClient
        with patch.object(
            sefaria_client_module.httpx,
            "AsyncClient",
            functools.partial(real_async_client, transport=httpx.MockTransport(handler)),
        ):
            try:
                await client._get_json("api/texts/Genesis.1.1")
                await client._post_form_json("api/name/Genesis", data={"q": "Genesis"})
            finally:
                await client.close()

        assert [r.method for r in seen] == ["GET", "POST"]
        return seen

    @pytest.mark.asyncio
    async def test_get_and_post_carry_sefaria_user_agent_with_environment(self, client):
        from django.test import override_settings

        with override_settings(ENVIRONMENT="prod"):
            seen = await self._issue_get_and_post(client)

        for request in seen:
            assert request.headers["User-Agent"] == "Sefaria/library-assistant (prod)"

    @pytest.mark.asyncio
    async def test_get_and_post_carry_bare_user_agent_without_environment(self, client):
        from django.test import override_settings

        with override_settings(ENVIRONMENT=""):
            seen = await self._issue_get_and_post(client)

        for request in seen:
            assert request.headers["User-Agent"] == "Sefaria/library-assistant"

    def test_environment_is_sanitized(self):
        from django.test import override_settings

        from chat.V2.agent.sefaria_client import _user_agent

        with override_settings(ENVIRONMENT="  (pr\nod)  "):
            assert _user_agent() == "Sefaria/library-assistant (prod)"

    def test_service_name_can_be_overridden(self, monkeypatch):
        from django.test import override_settings

        from chat.V2.agent.sefaria_client import _user_agent

        monkeypatch.setenv("SEFARIA_USER_AGENT_SERVICE", "m(cp)\r\n")
        with override_settings(ENVIRONMENT="prod"):
            assert _user_agent() == "Sefaria/mcp (prod)"

    def test_works_without_django_settings(self, monkeypatch):
        """The public MCP server runs the tool layer without configuring Django."""
        from django.conf import settings

        from chat.V2.agent.sefaria_client import _user_agent

        monkeypatch.setattr(type(settings), "configured", property(lambda self: False))
        monkeypatch.setenv("ENVIRONMENT", "dev")
        assert _user_agent() == "Sefaria/library-assistant (dev)"
        monkeypatch.delenv("ENVIRONMENT")
        assert _user_agent() == "Sefaria/library-assistant"


class TestManuscriptImageFetch:
    """get_manuscript_image fetches a caller-supplied URL, so it must not be an open proxy."""

    GOOD_URL = "https://manuscripts.sefaria.org/leningrad-color/BIB_LENCDX_F001B.jpg"

    async def _fetch(self, client, url, handler):
        import functools

        import httpx

        from chat.V2.agent import sefaria_client as sefaria_client_module

        seen: list[str] = []

        def recording(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            return handler(request)

        real_async_client = httpx.AsyncClient
        with patch.object(
            sefaria_client_module.httpx,
            "AsyncClient",
            functools.partial(real_async_client, transport=httpx.MockTransport(recording)),
        ):
            try:
                return await client.get_manuscript_image(url), seen
            finally:
                await client.close()

    @staticmethod
    def _image(request, body=b"\xff\xd8jpeg", **headers):
        import httpx

        return httpx.Response(200, content=body, headers={"content-type": "image/jpeg", **headers})

    async def test_fetches_sefaria_manuscript_images(self, client):
        result, seen = await self._fetch(client, self.GOOD_URL, self._image)
        assert seen == [self.GOOD_URL]
        assert result["mime_type"] == "image/jpeg"
        assert result["size"] == 6
        assert result["filename"] == "BIB_LENCDX_F001B.jpg"

    @pytest.mark.parametrize(
        "url",
        [
            "http://manuscripts.sefaria.org/a.jpg",  # not https
            "https://www.sefaria.org/a.jpg",  # another Sefaria host
            "https://manuscripts.sefaria.org.evil.example/a.jpg",
            "https://evil.example/a.jpg",
            "https://manuscripts.sefaria.org:8443/a.jpg",
            "https://user@manuscripts.sefaria.org/a.jpg",
            "http://127.0.0.1:9090/",
            "http://169.254.169.254/computeMetadata/v1/",
            "file:///etc/passwd",
        ],
    )
    async def test_rejects_other_urls_without_fetching(self, client, url):
        with pytest.raises(ValueError, match="manuscripts.sefaria.org"):
            await self._fetch(client, url, self._image)

    async def test_does_not_follow_redirects(self, client):
        import httpx

        def redirect(request):
            return httpx.Response(302, headers={"location": "http://127.0.0.1:9090/"})

        with pytest.raises(ValueError, match="HTTP 302"):
            await self._fetch(client, self.GOOD_URL, redirect)

    async def test_rejects_non_image_content(self, client):
        import httpx

        def text(request):
            return httpx.Response(200, text="secret", headers={"content-type": "text/plain"})

        with pytest.raises(ValueError, match="did not return an image"):
            await self._fetch(client, self.GOOD_URL, text)

    async def test_rejects_oversized_images_by_header_and_by_body(self, client):
        from chat.V2.agent import sefaria_client as sefaria_client_module

        with patch.object(sefaria_client_module, "MAX_MANUSCRIPT_IMAGE_BYTES", 4):
            with pytest.raises(ValueError, match="larger than"):
                await self._fetch(client, self.GOOD_URL, self._image)

            def lying(request):
                return self._image(request, body=b"0123456789", **{"content-length": "1"})

            with pytest.raises(ValueError, match="larger than"):
                await self._fetch(client, self.GOOD_URL, lying)


@pytest.fixture
def chat_logs(caplog):
    """caplog also for the "chat" logger tree, which does not propagate to the root."""
    import logging

    chat_logger = logging.getLogger("chat")
    chat_logger.addHandler(caplog.handler)
    yield caplog
    chat_logger.removeHandler(caplog.handler)


class TestApiKeyHeader:
    """SEFARIA_API_KEY is sent as x-api-key on every Sefaria API request.

    knn-search also keeps its Bearer token. The manuscript image host is not a Sefaria
    API host, so the key must not reach it.
    """

    FAKE_KEY = "sfr_test_fake"
    FAKE_BEARER = "bearer-test-fake"

    async def _run(
        self,
        monkeypatch,
        call,
        handler=None,
        base_url="https://www.sefaria.org",
        **client_kwargs,
    ):
        import functools

        import httpx

        from chat.V2.agent import sefaria_client as sefaria_client_module

        seen: list[httpx.Request] = []

        def recording(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if handler is not None:
                return handler(request)
            if request.method == "GET" and request.url.path == "/api/sheets/7":
                return httpx.Response(
                    200, json={"id": 7, "owner": "42", "dateModified": "d", "sources": []}
                )
            return httpx.Response(200, json={})

        real_async_client = httpx.AsyncClient
        monkeypatch.setattr(
            sefaria_client_module.httpx,
            "AsyncClient",
            functools.partial(real_async_client, transport=httpx.MockTransport(recording)),
        )
        client = SefariaClient(base_url=base_url, **client_kwargs)
        try:
            await call(client)
        finally:
            await client.close()
        return seen

    @staticmethod
    async def _every_helper(client):
        client.set_user_session("42", "session-test-fake")
        await client._get_json("api/calendars")
        await client._search("love")
        await client._post_form_json("api/sheets/", {"json": "{}"})
        await client.semantic_search("love")
        await client.clarify_search_path_filter("Likutei Moharan")
        await client.update_source_sheet(7, title="New")
        await client.list_topic_prompts()

    EVERY_PATH = [
        ("GET", "/api/calendars"),
        ("POST", "/api/search-wrapper/es8"),
        ("POST", "/api/sheets/"),
        ("POST", "/api/knn-search"),
        ("GET", "/api/search-path-filter/Likutei%20Moharan"),
        ("GET", "/api/sheets/7"),
        ("POST", "/api/sheets/"),
        ("GET", "/api/admin/topic-prompts"),
    ]

    async def test_every_request_path_carries_x_api_key(self, monkeypatch):
        monkeypatch.setenv("SEFARIA_API_KEY", self.FAKE_KEY)
        monkeypatch.delenv("SEMANTIC_SEARCH_API_TOKEN", raising=False)

        seen = await self._run(monkeypatch, self._every_helper)

        assert [(r.method, r.url.raw_path.decode().split("?")[0]) for r in seen] == self.EVERY_PATH
        for request in seen:
            assert request.headers["x-api-key"] == self.FAKE_KEY, request.url

    async def test_knn_search_keeps_bearer_alongside_x_api_key(self, monkeypatch):
        monkeypatch.setenv("SEFARIA_API_KEY", self.FAKE_KEY)
        monkeypatch.setenv("SEMANTIC_SEARCH_API_TOKEN", self.FAKE_BEARER)

        seen = await self._run(monkeypatch, lambda c: c.semantic_search("love"))

        assert len(seen) == 1
        assert seen[0].url.path == "/api/knn-search"
        assert seen[0].headers["x-api-key"] == self.FAKE_KEY
        assert seen[0].headers["authorization"] == f"Bearer {self.FAKE_BEARER}"

    async def test_no_x_api_key_when_key_unset(self, monkeypatch):
        monkeypatch.delenv("SEFARIA_API_KEY", raising=False)
        monkeypatch.setenv("SEMANTIC_SEARCH_API_TOKEN", self.FAKE_BEARER)

        seen = await self._run(monkeypatch, self._every_helper)

        assert seen
        for request in seen:
            assert "x-api-key" not in request.headers, request.url

    async def test_blank_key_is_treated_as_unset(self, monkeypatch):
        monkeypatch.setenv("SEFARIA_API_KEY", "   ")

        seen = await self._run(monkeypatch, self._every_helper)

        assert seen
        for request in seen:
            assert "x-api-key" not in request.headers, request.url

    async def test_manuscript_host_never_receives_the_key(self, monkeypatch):
        import httpx

        monkeypatch.setenv("SEFARIA_API_KEY", self.FAKE_KEY)
        image_url = "https://manuscripts.sefaria.org/leningrad-color/BIB_LENCDX_F001B.jpg"

        def image(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, content=b"\xff\xd8jpeg", headers={"content-type": "image/jpeg"}
            )

        seen = await self._run(
            monkeypatch, lambda c: c.get_manuscript_image(image_url), handler=image
        )

        assert [str(r.url) for r in seen] == [image_url]
        assert seen[0].headers.get("x-api-key", "") == ""
        assert self.FAKE_KEY not in str(seen[0].headers)

    async def test_key_value_never_appears_in_logs(self, monkeypatch, caplog):
        import logging

        import httpx

        monkeypatch.setenv("SEFARIA_API_KEY", self.FAKE_KEY)
        caplog.set_level(logging.DEBUG)

        def fail(request):
            return httpx.Response(500, json={"error": "boom"})

        async def call(client):
            with pytest.raises(httpx.HTTPStatusError):
                await client._get_json("api/calendars")

        await self._run(monkeypatch, call, handler=fail)

        assert caplog.records
        assert self.FAKE_KEY not in caplog.text
        for record in caplog.records:
            assert self.FAKE_KEY not in record.getMessage()

    async def test_key_only_goes_to_approved_hosts(self, monkeypatch):
        monkeypatch.setenv("SEFARIA_API_KEY", self.FAKE_KEY)
        monkeypatch.delenv("SEFARIA_API_KEY_EXTRA_HOSTS", raising=False)
        cases = {
            "https://www.sefaria.org": True,
            "https://sefaria.org": True,
            "https://www.personalization.cauldron.sefaria.org": True,
            "https://www.sefaria.org.il": True,
            "https://sefaria.org.il": True,
            "https://www.sefariapreprod.org": True,
            "https://www.sefariapreprod-il.org": True,
            "https://www.sefariastaging.org": False,
            "https://sefaria.org.il.evil.example.com": False,
            "https://notsefaria.org.il": False,
            "https://manuscripts.sefaria.org": False,
            "https://evil.example.com": False,
            "https://sefaria.org.evil.example.com": False,
            "https://notsefaria.org": False,
            "http://www.sefaria.org": False,
            "http://127.0.0.1:8000": False,
        }
        for base_url, expected in cases.items():
            seen = await self._run(
                monkeypatch, lambda c: c._get_json("api/calendars"), base_url=base_url
            )
            assert len(seen) == 1
            assert ("x-api-key" in seen[0].headers) is expected, base_url

    async def test_key_is_limited_to_the_base_host_and_its_www_apex_pair(self, monkeypatch):
        monkeypatch.setenv("SEFARIA_API_KEY", self.FAKE_KEY)
        monkeypatch.delenv("SEFARIA_API_KEY_EXTRA_HOSTS", raising=False)

        async def call(client):
            http = await client._get_client()
            for host in (
                "www.sefaria.org",
                "sefaria.org",
                "chat.sefaria.org",
                "storage.sefaria.org",
                "other.cauldron.sefaria.org",
                "manuscripts.sefaria.org",
            ):
                await http.get(f"https://{host}/api/calendars")

        seen = await self._run(monkeypatch, call, base_url="https://www.sefaria.org")

        sent = {r.url.host: "x-api-key" in r.headers for r in seen}
        assert sent == {
            "www.sefaria.org": True,
            "sefaria.org": True,
            "chat.sefaria.org": False,
            "storage.sefaria.org": False,
            "other.cauldron.sefaria.org": False,
            "manuscripts.sefaria.org": False,
        }

    async def test_cauldron_base_host_and_apex_get_the_key_but_not_other_sefaria_hosts(
        self, monkeypatch
    ):
        monkeypatch.setenv("SEFARIA_API_KEY", self.FAKE_KEY)
        monkeypatch.delenv("SEFARIA_API_KEY_EXTRA_HOSTS", raising=False)

        async def call(client):
            http = await client._get_client()
            for host in (
                "www.apisplit.cauldron.sefaria.org",
                "apisplit.cauldron.sefaria.org",
                "www.sefaria.org",
                "sefaria.org",
                "other.cauldron.sefaria.org",
            ):
                await http.get(f"https://{host}/api/calendars")

        seen = await self._run(
            monkeypatch, call, base_url="https://www.apisplit.cauldron.sefaria.org"
        )

        sent = {r.url.host: "x-api-key" in r.headers for r in seen}
        assert sent == {
            "www.apisplit.cauldron.sefaria.org": True,
            "apisplit.cauldron.sefaria.org": True,
            "www.sefaria.org": False,
            "sefaria.org": False,
            "other.cauldron.sefaria.org": False,
        }

    async def test_key_only_goes_to_the_base_url_port(self, monkeypatch):
        monkeypatch.setenv("SEFARIA_API_KEY", self.FAKE_KEY)
        monkeypatch.setenv("SEFARIA_API_KEY_EXTRA_HOSTS", "sefaria.internal.test")

        async def call(client):
            http = await client._get_client()
            for url in (
                "https://www.sefaria.org/api/calendars",
                "https://www.sefaria.org:443/api/calendars",
                "https://www.sefaria.org:8443/api/calendars",
                "https://www.sefaria.org:80/api/calendars",
            ):
                await http.get(url)

        seen = await self._run(monkeypatch, call)
        assert ["x-api-key" in r.headers for r in seen] == [True, True, False, False]

        async def call_internal(client):
            http = await client._get_client()
            await http.get("https://sefaria.internal.test:8443/api/calendars")
            await http.get("https://sefaria.internal.test/api/calendars")

        seen = await self._run(
            monkeypatch, call_internal, base_url="https://sefaria.internal.test:8443"
        )
        assert ["x-api-key" in r.headers for r in seen] == [True, False]

    async def test_url_with_userinfo_never_carries_the_key(self, monkeypatch):
        monkeypatch.setenv("SEFARIA_API_KEY", self.FAKE_KEY)

        async def call(client):
            http = await client._get_client()
            await http.get("https://user:pass@www.sefaria.org/api/calendars")
            await http.get("https://user@www.sefaria.org/api/calendars")

        seen = await self._run(monkeypatch, call)

        assert len(seen) == 2
        for request in seen:
            assert "x-api-key" not in request.headers, request.url

    async def test_trailing_dot_hosts_are_normalised(self, monkeypatch):
        monkeypatch.setenv("SEFARIA_API_KEY", self.FAKE_KEY)
        monkeypatch.setenv("SEFARIA_API_KEY_EXTRA_HOSTS", "sefaria.internal.test.")

        async def call(client):
            http = await client._get_client()
            for host in ("www.sefaria.org.", "sefaria.org", "evil.example.com."):
                await http.get(f"https://{host}/api/calendars")

        seen = await self._run(monkeypatch, call, base_url="https://www.sefaria.org.")
        assert ["x-api-key" in r.headers for r in seen] == [True, True, False]

        seen = await self._run(
            monkeypatch,
            lambda c: c._get_json("api/calendars"),
            base_url="https://sefaria.internal.test",
        )
        assert seen[0].headers["x-api-key"] == self.FAKE_KEY

    async def test_extra_hosts_env_adds_an_approved_host(self, monkeypatch):
        monkeypatch.setenv("SEFARIA_API_KEY", self.FAKE_KEY)
        monkeypatch.setenv("SEFARIA_API_KEY_EXTRA_HOSTS", "sefaria.internal.test, other.test")

        seen = await self._run(
            monkeypatch,
            lambda c: c._get_json("api/calendars"),
            base_url="https://sefaria.internal.test",
        )

        assert seen[0].headers["x-api-key"] == self.FAKE_KEY

    async def test_http_extra_host_never_carries_the_key(self, monkeypatch):
        monkeypatch.setenv("SEFARIA_API_KEY", self.FAKE_KEY)
        monkeypatch.setenv("SEFARIA_API_KEY_EXTRA_HOSTS", "sefaria.internal.test")

        seen = await self._run(
            monkeypatch,
            lambda c: c._get_json("api/calendars"),
            base_url="http://sefaria.internal.test",
        )

        assert len(seen) == 1
        assert "x-api-key" not in seen[0].headers

    async def test_https_to_http_redirect_on_extra_host_drops_the_key(self, monkeypatch):
        import httpx

        monkeypatch.setenv("SEFARIA_API_KEY", self.FAKE_KEY)
        monkeypatch.setenv("SEFARIA_API_KEY_EXTRA_HOSTS", "sefaria.internal.test")

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.scheme == "https":
                return httpx.Response(
                    302, headers={"location": "http://sefaria.internal.test/api/calendars"}
                )
            return httpx.Response(200, json={})

        async def call(client):
            http = await client._get_client()
            await http.get(f"{client.base_url}/api/calendars", follow_redirects=True)

        seen = await self._run(
            monkeypatch, call, handler=handler, base_url="https://sefaria.internal.test"
        )

        assert [r.url.scheme for r in seen] == ["https", "http"]
        assert seen[0].headers["x-api-key"] == self.FAKE_KEY
        assert "x-api-key" not in seen[1].headers

    async def test_absolute_url_to_another_host_never_carries_the_key(self, monkeypatch):
        monkeypatch.setenv("SEFARIA_API_KEY", self.FAKE_KEY)

        async def call(client):
            http = await client._get_client()
            await http.get("https://evil.example.com/steal")

        seen = await self._run(monkeypatch, call)

        assert [r.url.host for r in seen] == ["evil.example.com"]
        assert "x-api-key" not in seen[0].headers

    async def test_redirect_to_another_host_drops_the_key(self, monkeypatch):
        import httpx

        monkeypatch.setenv("SEFARIA_API_KEY", self.FAKE_KEY)

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "www.sefaria.org":
                return httpx.Response(302, headers={"location": "https://evil.example.com/x"})
            return httpx.Response(200, json={})

        async def call(client):
            http = await client._get_client()
            await http.get(f"{client.base_url}/api/calendars", follow_redirects=True)

        seen = await self._run(monkeypatch, call, handler=handler)

        assert [r.url.host for r in seen] == ["www.sefaria.org", "evil.example.com"]
        assert seen[0].headers["x-api-key"] == self.FAKE_KEY
        assert "x-api-key" not in seen[1].headers

    @pytest.mark.parametrize(
        "bad_key",
        [
            "sfr_test\r\nX-Injected: 1",
            "sfr test fake",
            "sfr_test\nfake_key",
            "short",
            "a" * 300,
            "sfr_test_\u05e9\u05dc\u05d5\u05dd",
        ],
    )
    async def test_malformed_key_is_never_sent_or_logged(self, monkeypatch, chat_logs, bad_key):
        import logging

        from chat.V2.agent import sefaria_client as sefaria_client_module

        monkeypatch.setattr(sefaria_client_module, "_warned_bad_keys", set())
        monkeypatch.setenv("SEFARIA_API_KEY", bad_key)
        chat_logs.set_level(logging.DEBUG)

        seen = await self._run(monkeypatch, self._every_helper)

        assert seen
        for request in seen:
            assert "x-api-key" not in request.headers, request.url
            assert "x-injected" not in request.headers
        assert bad_key.strip() not in chat_logs.text
        assert "X-Injected" not in chat_logs.text
        warnings = [r for r in chat_logs.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1

    async def test_malformed_key_warns_once(self, monkeypatch, chat_logs):
        import logging

        from chat.V2.agent import sefaria_client as sefaria_client_module

        monkeypatch.setattr(sefaria_client_module, "_warned_bad_keys", set())
        monkeypatch.setenv("SEFARIA_API_KEY", "bad key")
        chat_logs.set_level(logging.WARNING)

        await self._run(monkeypatch, lambda c: c._get_json("api/calendars"))
        await self._run(monkeypatch, lambda c: c._get_json("api/calendars"))

        assert len([r for r in chat_logs.records if r.levelno == logging.WARNING]) == 1

    async def test_explicit_api_key_none_sends_no_key_even_when_env_is_set(self, monkeypatch):
        monkeypatch.setenv("SEFARIA_API_KEY", self.FAKE_KEY)

        seen = await self._run(monkeypatch, self._every_helper, api_key=None)

        assert len(seen) == len(self.EVERY_PATH)
        for request in seen:
            assert "x-api-key" not in request.headers, request.url

    async def test_explicit_api_key_is_used(self, monkeypatch):
        monkeypatch.delenv("SEFARIA_API_KEY", raising=False)

        seen = await self._run(
            monkeypatch, lambda c: c._get_json("api/calendars"), api_key=self.FAKE_KEY
        )

        assert seen[0].headers["x-api-key"] == self.FAKE_KEY

    MCP_KEY = "sfr_mcpkey123"
    LA_KEY = "sfr_lakey456"

    async def test_chatbot_never_sends_mcp_key(self, monkeypatch):
        monkeypatch.setenv("SEFARIA_API_KEY", self.LA_KEY)
        monkeypatch.setenv("MCP_SEFARIA_API_KEY", self.MCP_KEY)
        monkeypatch.delenv("SEMANTIC_SEARCH_API_TOKEN", raising=False)

        seen = await self._run(monkeypatch, self._every_helper)

        assert seen
        for request in seen:
            assert request.headers["x-api-key"] == self.LA_KEY, request.url

    async def test_chatbot_sends_no_key_when_only_mcp_key_is_set(self, monkeypatch):
        monkeypatch.delenv("SEFARIA_API_KEY", raising=False)
        monkeypatch.setenv("MCP_SEFARIA_API_KEY", self.MCP_KEY)
        monkeypatch.delenv("SEMANTIC_SEARCH_API_TOKEN", raising=False)

        seen = await self._run(monkeypatch, self._every_helper)

        assert seen
        for request in seen:
            assert "x-api-key" not in request.headers, request.url

    def test_mcp_key_reader_returns_the_mcp_variable_only(self, monkeypatch):
        from chat.V2.agent import sefaria_client as sefaria_client_module

        monkeypatch.setenv("SEFARIA_API_KEY", self.LA_KEY)
        monkeypatch.delenv("MCP_SEFARIA_API_KEY", raising=False)
        assert sefaria_client_module._get_mcp_sefaria_api_key() is None

        monkeypatch.setenv("MCP_SEFARIA_API_KEY", f"  {self.MCP_KEY}  ")
        assert sefaria_client_module._get_mcp_sefaria_api_key() == self.MCP_KEY

    @pytest.mark.parametrize("bad_key", ["sfr key", "short", "sfr_test\nfake_key"])
    def test_malformed_mcp_key_is_dropped_with_constant_warning(
        self, monkeypatch, chat_logs, bad_key
    ):
        import logging

        from chat.V2.agent import sefaria_client as sefaria_client_module

        monkeypatch.setattr(sefaria_client_module, "_warned_bad_keys", set())
        monkeypatch.setenv("MCP_SEFARIA_API_KEY", bad_key)
        chat_logs.set_level(logging.DEBUG)

        assert sefaria_client_module._get_mcp_sefaria_api_key() is None
        assert sefaria_client_module._get_mcp_sefaria_api_key() is None

        assert bad_key.strip() not in chat_logs.text
        warnings = [r for r in chat_logs.records if r.levelno == logging.WARNING]
        assert [r.getMessage() for r in warnings] == [
            "MCP_SEFARIA_API_KEY is malformed; requests are sent without x-api-key"
        ]

    async def test_request_sefaria_decides_the_key_host(self, monkeypatch):
        """A widget request from the Hebrew site makes that site the base URL, so it gets the key."""
        from chat import sefaria_base_url

        monkeypatch.setenv("SEFARIA_API_KEY", self.FAKE_KEY)
        monkeypatch.setenv("SEMANTIC_SEARCH_API_TOKEN", self.FAKE_BEARER)
        monkeypatch.delenv("SEFARIA_API_KEY_EXTRA_HOSTS", raising=False)
        monkeypatch.setenv("SEFARIA_API_BASE_URL", "https://www.sefaria.org")
        sefaria_base_url._request_sefaria_base_url.set("https://www.sefaria.org.il")
        try:
            seen = await self._run(monkeypatch, lambda c: c.semantic_search("love"), base_url=None)
        finally:
            sefaria_base_url._request_sefaria_base_url.set(None)

        assert [r.url.host for r in seen] == ["www.sefaria.org.il"]
        assert seen[0].headers["x-api-key"] == self.FAKE_KEY
        assert seen[0].headers["authorization"] == f"Bearer {self.FAKE_BEARER}"
