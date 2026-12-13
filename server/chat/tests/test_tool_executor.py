"""Tests for SefariaToolExecutor - tool dispatch, error handling, result wrapping."""

from unittest.mock import AsyncMock, Mock

import pytest

from chat.V2.agent.tool_executor import (
    SefariaToolExecutor,
    ToolResult,
    describe_tool_call,
    resolve_tool_ref,
)


class TestToolResult:
    """Test ToolResult dataclass."""

    def test_successful_result(self):
        result = ToolResult(
            content=[{"type": "text", "text": "Some result"}],
            is_error=False,
        )
        assert result.is_error is False
        assert result.content[0]["text"] == "Some result"

    def test_error_result(self):
        result = ToolResult(
            content=[{"type": "text", "text": '{"error": "Something went wrong"}'}],
            is_error=True,
        )
        assert result.is_error is True


class TestSefariaToolExecutorInit:
    """Test SefariaToolExecutor initialization."""

    def test_init_with_default_client(self):
        executor = SefariaToolExecutor()
        assert executor.client is not None

    def test_init_with_custom_client(self):
        mock_client = Mock()
        executor = SefariaToolExecutor(client=mock_client)
        assert executor.client == mock_client


@pytest.fixture
def mock_client():
    """Create a mock Sefaria client with all async methods."""
    client = Mock()
    client.get_text = AsyncMock(return_value={"text": "In the beginning..."})
    client.text_search = AsyncMock(return_value={"results": []})
    client.get_current_calendar = AsyncMock(return_value={"date": "2024-01-15"})
    client.semantic_search = AsyncMock(return_value={"results": []})
    client.get_links_between_texts = AsyncMock(return_value={"links": []})
    client.search_in_book = AsyncMock(return_value={"results": []})
    client.search_in_dictionaries = AsyncMock(return_value={"entries": []})
    client.get_english_translations = AsyncMock(return_value={"translations": []})
    client.get_topic_details = AsyncMock(return_value={"topic": "shabbat"})
    client.clarify_name_argument = AsyncMock(return_value={"suggestions": []})
    client.clarify_search_path_filter = AsyncMock(return_value="Tanakh/Torah/Genesis")
    client.get_library_index = AsyncMock(return_value=[])
    client.get_available_manuscripts = AsyncMock(return_value={"manuscripts": []})
    client.get_manuscript_image = AsyncMock(return_value={"image_url": "http://..."})
    client.set_user_session = Mock()
    client.search_user_source_sheets = AsyncMock(return_value={"sheets": []})
    client.get_source_sheet = AsyncMock(return_value={"sources": []})
    client.create_source_sheet = AsyncMock(return_value={"id": 715437, "sources": []})
    client.validate_refs = AsyncMock(return_value=[{"input": "Genesis 1:1", "is_valid": True}])
    return client


@pytest.fixture
def executor(mock_client):
    """Create executor with mock client."""
    return SefariaToolExecutor(client=mock_client)


class TestToolDispatch:
    """Test tool dispatch to correct methods."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "tool_name,args,expected_method,expected_args",
        [
            ("get_text", {"reference": "Genesis 1:1"}, "get_text", ("Genesis 1:1",)),
            (
                "specific_keyword_search",
                {"query": "shabbat", "filters": "Talmud", "size": 20},
                "text_search",
                ("shabbat", "Talmud", 20),
            ),
            ("specific_keyword_search", {"query": "prayer"}, "text_search", ("prayer", None, 10)),
            ("get_current_calendar", {}, "get_current_calendar", ()),
            (
                "semantic_search",
                {"query": "meaning of life", "filters": "Philosophy"},
                "semantic_search",
                ("meaning of life", None, 10),
            ),
            (
                "get_links_between_texts",
                {"reference": "Genesis 1:1", "with_text": "1"},
                "get_links_between_texts",
                ("Genesis 1:1", "1"),
            ),
            (
                "get_links_between_texts",
                {"reference": "Genesis 1:1", "with_text": "1", "category": "Commentary"},
                "get_links_between_texts",
                ("Genesis 1:1", "1", "Commentary"),
            ),
            (
                "search_in_book",
                {"query": "light", "book_name": "Genesis", "size": 5},
                "search_in_book",
                ("light", "Genesis", 5),
            ),
            (
                "search_in_book",
                {"query": "light", "book_title": "Genesis"},
                "search_in_book",
                ("light", "Genesis", 10),
            ),
            ("search_in_dictionaries", {"query": "torah"}, "search_in_dictionaries", ("torah",)),
            (
                "get_english_translations",
                {"reference": "Psalm 23:1"},
                "get_english_translations",
                ("Psalm 23:1",),
            ),
            (
                "validate_refs",
                {"refs": ["Genesis 1:1"]},
                "validate_refs",
                (["Genesis 1:1"],),
            ),
            (
                "get_topic_details",
                {"topic_slug": "shabbat", "with_links": True, "with_refs": True},
                "get_topic_details",
                ("shabbat", True, True),
            ),
            (
                "clarify_name_argument",
                {"name": "rashi", "limit": 5, "type_filter": "Person"},
                "clarify_name_argument",
                ("rashi", 5, "Person"),
            ),
            (
                "clarify_search_path_filter",
                {"book_name": "Genesis"},
                "clarify_search_path_filter",
                ("Genesis",),
            ),
            (
                "get_available_manuscripts",
                {"reference": "Genesis 1:1"},
                "get_available_manuscripts",
                ("Genesis 1:1",),
            ),
            (
                "get_manuscript_image",
                {
                    "image_url": "http://example.com/image.jpg",
                    "manuscript_title": "Leningrad Codex",
                },
                "get_manuscript_image",
                ("http://example.com/image.jpg", "Leningrad Codex"),
            ),
            (
                "search_user_source_sheets",
                {"query": "Sabbath prohibitions", "limit": 5},
                "search_user_source_sheets",
                ("Sabbath prohibitions", 5),
            ),
            ("get_source_sheet", {"sheet_id": 702510}, "get_source_sheet", (702510,)),
            (
                "create_source_sheet",
                {
                    "title": "Bereshit",
                    "summary": "A starter sheet",
                    "sources": [{"outsideText": "<p>hi there</p>", "node": 1}],
                },
                "create_source_sheet",
                ("Bereshit", "A starter sheet", [{"outsideText": "<p>hi there</p>", "node": 1}]),
            ),
        ],
    )
    async def test_dispatch(
        self, executor, mock_client, tool_name, args, expected_method, expected_args
    ):
        result = await executor.execute(tool_name, args)
        getattr(mock_client, expected_method).assert_called_once_with(*expected_args)
        assert result.is_error is False

    @pytest.mark.asyncio
    async def test_catalog_get_node_dispatches_to_catalog_service(self, executor):
        executor.catalog_service.get_node = AsyncMock(return_value={"found": True})
        result = await executor.execute(
            "catalog_get_node",
            {"identifier": "Tanakh/Torah", "identifier_type": "path", "child_limit": 5},
        )
        executor.catalog_service.get_node.assert_called_once_with(
            "Tanakh/Torah", identifier_type="path", child_limit=5
        )
        assert result.is_error is False

    @pytest.mark.asyncio
    async def test_clarify_search_path_filter_wraps_filter_path(self, executor):
        result = await executor.execute("clarify_search_path_filter", {"book_name": "Genesis"})
        executor.client.clarify_search_path_filter.assert_called_once_with("Genesis")
        assert result.is_error is False
        assert '"filter_path": "Tanakh/Torah/Genesis"' in result.content[0]["text"]

    @pytest.mark.asyncio
    async def test_catalog_get_children_dispatches_to_catalog_service(self, executor):
        executor.catalog_service.get_children = AsyncMock(return_value={"found": True})
        result = await executor.execute(
            "catalog_get_children",
            {"path": "Tanakh", "child_type": "book", "limit": 3, "offset": 2},
        )
        executor.catalog_service.get_children.assert_called_once_with(
            "Tanakh", child_type="book", limit=3, offset=2
        )
        assert result.is_error is False

    @pytest.mark.asyncio
    async def test_catalog_search_dispatches_to_catalog_service(self, executor):
        executor.catalog_service.search = AsyncMock(return_value={"results": []})
        result = await executor.execute(
            "catalog_search",
            {"query": "rashi", "node_type": "book", "category_path": "Tanakh", "limit": 4},
        )
        executor.catalog_service.search.assert_called_once_with(
            "rashi", node_type="book", category_path="Tanakh", limit=4
        )
        assert result.is_error is False

    @pytest.mark.asyncio
    async def test_catalog_query_dispatches_to_catalog_service(self, executor):
        executor.catalog_service.query = AsyncMock(return_value={"results": []})
        result = await executor.execute(
            "catalog_query",
            {
                "node_type": "book",
                "filters": {"creator": "Rashi"},
                "select": ["title"],
                "limit": 2,
                "offset": 1,
            },
        )
        executor.catalog_service.query.assert_called_once_with(
            node_type="book",
            filters={"creator": "Rashi"},
            select=["title"],
            limit=2,
            offset=1,
        )
        assert result.is_error is False

    def test_set_message_context_sets_client_user_session(self, executor, mock_client):
        from chat.V2.agent import MessageContext

        context = MessageContext(
            user_id="hashed-user",
            sefaria_user_id="186013",
            encrypted_user_token="encrypted-token",
        )

        executor.set_message_context(context)

        mock_client.set_user_session.assert_called_once_with("186013", "encrypted-token")


class TestErrorHandling:
    """Test error handling in tool execution."""

    @pytest.mark.asyncio
    async def test_unknown_tool(self):
        executor = SefariaToolExecutor(client=Mock())
        result = await executor.execute("unknown_tool", {})
        assert result.is_error is True
        assert "Unknown tool" in result.content[0]["text"]

    @pytest.mark.asyncio
    async def test_client_exception(self):
        mock_client = Mock()
        mock_client.get_text = AsyncMock(side_effect=Exception("API Error"))
        executor = SefariaToolExecutor(client=mock_client)

        result = await executor.execute("get_text", {"reference": "Genesis 1:1"})
        assert result.is_error is True
        assert "API Error" in result.content[0]["text"]


class TestResultWrapping:
    """Test result wrapping methods."""

    @pytest.fixture
    def executor(self):
        return SefariaToolExecutor(client=Mock())

    @pytest.mark.parametrize(
        "input_data,check_func",
        [
            ("Simple text result", lambda r: r.content[0]["text"] == "Simple text result"),
            ({"key": "value", "number": 123}, lambda r: '"key": "value"' in r.content[0]["text"]),
            ([1, 2, 3], lambda r: all(str(n) in r.content[0]["text"] for n in [1, 2, 3])),
            ({"hebrew": "בראשית"}, lambda r: "בראשית" in r.content[0]["text"]),
        ],
    )
    def test_wrap_result(self, executor, input_data, check_func):
        result = executor._wrap(input_data)
        assert result.is_error is False
        assert result.content[0]["type"] == "text"
        assert check_func(result)

    def test_wrap_error(self, executor):
        result = executor._wrap_error("Something went wrong")
        assert result.is_error is True
        assert "error" in result.content[0]["text"]
        assert "Something went wrong" in result.content[0]["text"]


class TestDescribeToolCall:
    """Test describe_tool_call function."""

    @pytest.mark.parametrize(
        "tool_name,args,expected_phrases",
        [
            ("specific_keyword_search", {"query": "shabbat"}, ["Searching texts", "shabbat"]),
            (
                "specific_keyword_search",
                {"query": "prayer", "filters": "Talmud"},
                ["prayer", "Talmud"],
            ),
            ("get_text", {"reference": "Genesis 1:1"}, ["Fetching text", "Genesis 1:1"]),
            ("validate_refs", {"refs": ["Genesis 1:1"]}, ["Validating refs", "Genesis 1:1"]),
            (
                "search_user_source_sheets",
                {"query": "halacha workflow"},
                ["user's source sheets", "halacha workflow"],
            ),
            ("get_source_sheet", {"sheet_id": 702510}, ["source sheet", "702510"]),
            (
                "create_source_sheet",
                {"title": "Bereshit"},
                ["Creating source sheet", "Bereshit"],
            ),
            (
                "semantic_search",
                {"query": "meaning of life"},
                ["Semantic search", "meaning of life"],
            ),
            (
                "search_in_book",
                {"query": "light", "book_name": "Genesis"},
                ["Searching in", "Genesis", "light"],
            ),
            (
                "get_links_between_texts",
                {"reference": "Exodus 20:1"},
                ["Finding links", "Exodus 20:1"],
            ),
            ("get_topic_details", {"topic_slug": "shabbat"}, ["topic details", "shabbat"]),
            ("get_current_calendar", {}, ["calendar"]),
            ("clarify_name_argument", {"name": "rashi"}, ["Clarifying name", "rashi"]),
            (
                "clarify_search_path_filter",
                {"book_name": "Genesis"},
                ["Resolving book filter", "Genesis"],
            ),
            (
                "catalog_get_node",
                {"identifier": "Tanakh/Torah"},
                ["catalog node", "Tanakh/Torah"],
            ),
            (
                "catalog_get_children",
                {"path": "Tanakh"},
                ["catalog children", "Tanakh"],
            ),
            ("catalog_search", {"query": "rashi"}, ["Searching catalog", "rashi"]),
            ("catalog_query", {}, ["Querying cached catalog"]),
            ("unknown_tool", {"arg": "value"}, ["Running tool", "unknown_tool"]),
        ],
    )
    def test_describe_tool(self, tool_name, args, expected_phrases):
        desc = describe_tool_call(tool_name, args)
        for phrase in expected_phrases:
            assert phrase in desc

    def test_truncates_long_values(self):
        long_query = "x" * 200
        desc = describe_tool_call("specific_keyword_search", {"query": long_query})
        assert "..." in desc or "…" in desc
        assert len(desc) < len(long_query) + 50


@pytest.mark.asyncio
async def test_resolve_tool_ref_for_get_text():
    client = AsyncMock()
    client.resolve_ref = AsyncMock(
        return_value={
            "is_ref": True,
            "url_ref": "Genesis.1.1",
            "en": "Genesis 1:1",
            "he": "x",
        }
    )
    result = await resolve_tool_ref(client, "get_text", {"reference": "Genesis 1:1"})
    assert result["url_ref"] == "Genesis.1.1"
    client.resolve_ref.assert_awaited_once_with("Genesis 1:1")


@pytest.mark.asyncio
async def test_resolve_tool_ref_for_non_ref_tool():
    client = AsyncMock()
    client.resolve_ref = AsyncMock()
    result = await resolve_tool_ref(client, "text_search", {"query": "shabbat"})
    assert result is None
    client.resolve_ref.assert_not_awaited()


class TestResultBounds:
    """size/limit come from anonymous callers on the public MCP server, so they are clamped."""

    @pytest.mark.parametrize(("given", "sent"), [(10_000, 100), (0, 1), (-5, 1), (25, 25)])
    async def test_search_size_is_clamped(self, executor, mock_client, given, sent):
        await executor.execute("specific_keyword_search", {"query": "x", "size": given})
        assert mock_client.text_search.await_args.args[2] == sent

    async def test_defaults_are_kept_when_absent(self, executor, mock_client):
        await executor.execute("search_in_book", {"query": "x", "book_name": "Genesis"})
        assert mock_client.search_in_book.await_args.args[2] == 10
        await executor.execute("clarify_name_argument", {"name": "Gen"})
        assert mock_client.clarify_name_argument.await_args.args[1] is None

    def test_every_size_and_limit_schema_is_bounded(self):
        from chat.V2.agent.tool_schemas import ALL_TOOLS, MAX_RESULTS

        for name, schema in ALL_TOOLS.items():
            for key in ("size", "limit"):
                prop = schema["input_schema"]["properties"].get(key)
                if prop is not None:
                    assert prop.get("maximum") == MAX_RESULTS, (name, key)
                    assert prop.get("minimum") == 1, (name, key)


class TestValidateRefsBounds:
    async def test_duplicates_are_dropped_and_the_list_is_clamped(self, executor, mock_client):
        from chat.V2.agent.tool_schemas import MAX_REFS_PER_VALIDATION

        refs = ["Genesis 1:1"] * 1200 + [f"Genesis 1:{i}" for i in range(2, 200)]
        await executor.execute("validate_refs", {"refs": refs})
        sent = mock_client.validate_refs.await_args.args[0]
        assert sent[0] == "Genesis 1:1"
        assert len(sent) == MAX_REFS_PER_VALIDATION
        assert len(set(sent)) == len(sent)

    def test_schema_bounds_the_list(self):
        from chat.V2.agent.tool_schemas import ALL_TOOLS, MAX_REFS_PER_VALIDATION

        refs = ALL_TOOLS["validate_refs"]["input_schema"]["properties"]["refs"]
        assert refs["maxItems"] == MAX_REFS_PER_VALIDATION


class TestBoundedResults:
    """Chatbot path (bound_results=True): capped, compact, book-level refs refused."""

    @pytest.fixture
    def client(self):
        client = Mock()
        client.get_text = AsyncMock(return_value={"text": "x" * 50_000})
        client.clarify_name_argument = AsyncMock(return_value={"completions": []})
        client.resolve_ref = AsyncMock(
            return_value={"is_ref": True, "url_ref": "Genesis.1", "en": "Genesis 1", "he": ""}
        )
        return client

    @pytest.mark.asyncio
    async def test_oversized_result_is_cut_with_marker_and_continuation(self, client):
        from chat.V2.agent.tool_executor import MAX_TOOL_RESULT_CHARS

        result = await SefariaToolExecutor(client, bound_results=True).execute(
            "get_text", {"reference": "Genesis 1"}
        )
        text = result.content[0]["text"]
        assert not result.is_error
        assert text.startswith('{"text":"xxx')
        assert "[TRUNCATED" in text and "Genesis 1" in text
        assert len(text) < MAX_TOOL_RESULT_CHARS + 600

    @pytest.mark.asyncio
    async def test_small_result_is_compact_json_without_marker(self, client):
        client.get_text = AsyncMock(return_value={"text": ["a", "b"]})
        result = await SefariaToolExecutor(client, bound_results=True).execute(
            "get_text", {"reference": "Genesis 1"}
        )
        assert result.content[0]["text"] == '{"text":["a","b"]}'

    @pytest.mark.asyncio
    async def test_book_level_ref_is_refused_without_fetching(self, client):
        client.resolve_ref = self._resolver(
            {
                "Berakhot": {"is_ref": True, "url_ref": "Berakhot", "en": "Berakhot", "he": ""},
                "Berakhot 2": {"is_ref": True, "url_ref": "Berakhot.2a", "en": "Berakhot 2a"},
            }
        )
        result = await SefariaToolExecutor(client, bound_results=True).execute(
            "get_text", {"reference": "Berakhot"}
        )
        assert result.is_error
        assert "whole book" in result.content[0]["text"]
        client.get_text.assert_not_called()

    @staticmethod
    def _resolver(table):
        async def resolve(ref):
            return table.get(ref)

        return AsyncMock(side_effect=resolve)

    @pytest.mark.asyncio
    async def test_genesis_is_refused_as_a_whole_book(self, client):
        client.resolve_ref = self._resolver(
            {
                "Genesis": {"is_ref": True, "url_ref": "Genesis", "en": "Genesis", "he": ""},
                "Genesis 2": {"is_ref": True, "url_ref": "Genesis.2", "en": "Genesis 2", "he": ""},
            }
        )
        result = await SefariaToolExecutor(client, bound_results=True).execute(
            "get_text", {"reference": "Genesis"}
        )
        assert result.is_error
        assert "whole book" in result.content[0]["text"]
        client.get_text.assert_not_called()

    @pytest.mark.asyncio
    async def test_single_chapter_book_is_not_refused(self, client):
        client.resolve_ref = self._resolver(
            {
                "Obadiah": {"is_ref": True, "url_ref": "Obadiah", "en": "Obadiah", "he": ""},
                "Obadiah 2": {
                    "is_ref": True,
                    "url_ref": "Obadiah.1.2",
                    "en": "Obadiah 1:2",
                    "he": "",
                },
            }
        )
        result = await SefariaToolExecutor(client, bound_results=True).execute(
            "get_text", {"reference": "Obadiah"}
        )
        assert not result.is_error
        client.get_text.assert_called_once_with("Obadiah")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("name", "url_ref", "probe"),
        [
            # A probe that resolves to a section of the node, or does not resolve at all.
            ("Pesach Haggadah, Kadesh", "Pesach_Haggadah,_Kadesh", "Pesach_Haggadah,_Kadesh.2"),
            ("Pesach Haggadah, Kadesh", "Pesach_Haggadah,_Kadesh", None),
            ("Ramban on Genesis, Introduction", "Ramban_on_Genesis,_Introduction", None),
            (
                "Ramban on Genesis, Introduction",
                "Ramban_on_Genesis,_Introduction",
                "Ramban_on_Genesis,_Introduction.2",
            ),
        ],
    )
    async def test_named_leaf_node_is_not_refused_when_the_probe_is_unclear(
        self, client, name, url_ref, probe
    ):
        ref = name
        table = {ref: {"is_ref": True, "url_ref": url_ref, "en": name, "he": ""}}
        if probe:
            table[f"{name} 2"] = {"is_ref": True, "url_ref": probe, "en": f"{name} 2"}
        client.resolve_ref = self._resolver(table)
        result = await SefariaToolExecutor(client, bound_results=True).execute(
            "get_text", {"reference": ref}
        )
        assert not result.is_error
        client.get_text.assert_called_once_with(ref)

    @pytest.mark.asyncio
    async def test_book_is_not_refused_when_the_probe_does_not_resolve(self, client):
        client.resolve_ref = self._resolver(
            {"Zohar": {"is_ref": True, "url_ref": "Zohar", "en": "Zohar", "he": ""}}
        )
        result = await SefariaToolExecutor(client, bound_results=True).execute(
            "get_text", {"reference": "Zohar"}
        )
        assert not result.is_error

    @pytest.mark.asyncio
    async def test_sefaria_error_body_is_passed_through(self, client):
        import httpx

        request = httpx.Request("GET", "https://x/api/v3/texts/Zohar")
        response = httpx.Response(
            400, json={"error": "Please pass a more specific ref"}, request=request
        )
        client.get_text = AsyncMock(
            side_effect=httpx.HTTPStatusError("400", request=request, response=response)
        )
        result = await SefariaToolExecutor(client, bound_results=True).execute(
            "get_text", {"reference": "Genesis 1"}
        )
        assert result.is_error
        assert "more specific ref" in result.content[0]["text"]

    @staticmethod
    def _not_found(client):
        import httpx

        request = httpx.Request("GET", "https://x/api/v3/texts/Ramban")
        response = httpx.Response(404, json={"error": "Unknown ref"}, request=request)
        client.get_text = AsyncMock(
            side_effect=httpx.HTTPStatusError("404", request=request, response=response)
        )

    @pytest.mark.asyncio
    async def test_failed_ref_gets_suggestions_from_the_name_api(self, client):
        self._not_found(client)
        client.clarify_name_argument = AsyncMock(
            return_value={
                "completions": ["Ramban on Sukkah", "Rashba on Sukkah", "Ran on Sukkah", "x"]
            }
        )
        result = await SefariaToolExecutor(client, bound_results=True).execute(
            "get_text", {"reference": "Ramban on Sukkah 9b"}
        )
        text = result.content[0]["text"]
        assert result.is_error and "Unknown ref" in text
        assert "Ramban on Sukkah; Rashba on Sukkah; Ran on Sukkah" in text and "; x" not in text
        assert "search_in_book/clarify_name_argument" in text
        client.clarify_name_argument.assert_awaited_once_with("Ramban on Sukkah", 3)

    @pytest.mark.asyncio
    async def test_title_with_digits_keeps_its_numeral_words(self, client):
        self._not_found(client)
        client.clarify_name_argument = AsyncMock(return_value={"completions": ["II Kings"]})
        result = await SefariaToolExecutor(client, bound_results=True).execute(
            "get_text", {"reference": "II Kings 2:1"}
        )
        assert "Suggestions: II Kings" in result.content[0]["text"]
        client.clarify_name_argument.assert_awaited_once_with("II Kings", 3)

    @pytest.mark.asyncio
    async def test_valid_ref_per_name_api_gets_no_suggestions(self, client):
        self._not_found(client)
        client.clarify_name_argument = AsyncMock(
            return_value={"is_ref": True, "completions": ["Ramban on Sukkah"]}
        )
        result = await SefariaToolExecutor(client, bound_results=True).execute(
            "get_text", {"reference": "Ramban on Sukkah 9b"}
        )
        assert "Suggestions:" not in result.content[0]["text"]

    @pytest.mark.asyncio
    async def test_bad_request_400_gets_the_repair_hint(self, client):
        import httpx

        request = httpx.Request("GET", "https://x/api/v3/texts/Zohar")
        response = httpx.Response(400, json={"error": "Bad ref"}, request=request)
        client.get_text = AsyncMock(
            side_effect=httpx.HTTPStatusError("400", request=request, response=response)
        )
        client.clarify_name_argument = AsyncMock(return_value={"completions": ["Zohar"]})
        result = await SefariaToolExecutor(client, bound_results=True).execute(
            "get_text", {"reference": "Zohar 1:205b"}
        )
        text = result.content[0]["text"]
        assert result.is_error and "Bad ref" in text and "Suggestions: Zohar" in text
        assert "does not exist in that form" in text

    @pytest.mark.asyncio
    async def test_failed_ref_without_suggestions_keeps_error_and_hint(self, client):
        self._not_found(client)
        client.clarify_name_argument = AsyncMock(return_value={"completions": []})
        result = await SefariaToolExecutor(client, bound_results=True).execute(
            "get_text", {"reference": "Zohar 1:205b"}
        )
        text = result.content[0]["text"]
        assert "Unknown ref" in text and "Suggestions:" not in text
        assert "does not exist in that form" in text

    @staticmethod
    def _http_error(client, status, body):
        import httpx

        request = httpx.Request("GET", "https://x/api/v3/texts/Zohar")
        response = httpx.Response(status, json=body, request=request)
        client.get_text = AsyncMock(
            side_effect=httpx.HTTPStatusError(str(status), request=request, response=response)
        )

    @pytest.mark.asyncio
    async def test_hint_is_neutral_when_the_error_does_not_say_the_ref_is_unknown(self, client):
        self._http_error(client, 400, {"error": "Please pass a more specific ref"})
        client.clarify_name_argument = AsyncMock(return_value={"completions": []})
        result = await SefariaToolExecutor(client, bound_results=True).execute(
            "get_text", {"reference": "Zohar 1:205b"}
        )
        text = result.content[0]["text"]
        assert "more specific ref" in text and "does not exist" not in text
        assert "search_in_book/clarify_name_argument" in text

    @pytest.mark.asyncio
    async def test_slow_name_api_does_not_hold_up_the_error(self, client, monkeypatch):
        import asyncio

        from chat.V2.agent import tool_executor

        monkeypatch.setattr(tool_executor, "REF_REPAIR_LOOKUP_TIMEOUT_S", 0.05)

        async def never(*args):
            await asyncio.sleep(10)

        self._not_found(client)
        client.clarify_name_argument = never
        result = await asyncio.wait_for(
            SefariaToolExecutor(client, bound_results=True).execute(
                "get_text", {"reference": "Zohar 1:205b"}
            ),
            timeout=2,
        )
        text = result.content[0]["text"]
        assert "Unknown ref" in text and "Suggestions:" not in text
        assert "does not exist in that form" in text

    @pytest.mark.asyncio
    async def test_mcp_path_gets_no_repair_hint(self, client):
        self._not_found(client)
        client.clarify_name_argument = AsyncMock()
        result = await SefariaToolExecutor(client).execute(
            "get_text", {"reference": "Zohar 1:205b"}
        )
        assert result.is_error and "does not exist in that form" not in result.content[0]["text"]
        client.clarify_name_argument.assert_not_called()

    @pytest.mark.asyncio
    async def test_default_executor_result_unchanged_for_mcp(self, client):
        executor = SefariaToolExecutor(client)
        result = await executor.execute("get_text", {"reference": "Genesis 1"})
        text = result.content[0]["text"]
        assert len(text) > 50_000 and "[TRUNCATED" not in text
        assert text.startswith('{\n  "text"')
        client.resolve_ref.assert_not_called()


class TestSemanticSearchTrim:
    """semantic_search: no filters passed; the chatbot path trims, MCP is unchanged."""

    @staticmethod
    def _client(hits):
        client = Mock()
        client.semantic_search = AsyncMock(return_value={"results": hits})
        return client

    @pytest.mark.asyncio
    async def test_chatbot_path_keeps_top_ten_with_short_excerpts_and_no_linked_refs(self):
        import json

        hits = [{"ref": f"Genesis 1:{i}", "text": "y" * 1300} for i in range(25)]
        client = self._client(hits)
        result = await SefariaToolExecutor(client, bound_results=True).execute(
            "semantic_search", {"query": "light", "filters": {"x": 1}}
        )
        client.semantic_search.assert_awaited_once_with(
            "light", None, 10, include_linked_refs=False
        )
        out = json.loads(result.content[0]["text"])["results"]
        assert len(out) == 10
        assert all(len(h["text"]) == 303 for h in out)
        assert out[0]["ref"] == "Genesis 1:0"

    @pytest.mark.asyncio
    async def test_mcp_path_is_not_trimmed(self):
        import json

        hits = [{"ref": f"Genesis 1:{i}", "text": "y" * 1300} for i in range(25)]
        client = self._client(hits)
        result = await SefariaToolExecutor(client).execute("semantic_search", {"query": "light"})
        client.semantic_search.assert_awaited_once_with("light", None, 10)
        out = json.loads(result.content[0]["text"])["results"]
        assert len(out) == 25 and len(out[0]["text"]) == 1300


async def test_search_in_book_without_a_book_name_is_a_tool_error(executor, mock_client):
    result = await executor.execute("search_in_book", {"query": "light"})
    assert result.is_error
    assert "book_name" in str(result.content)
    mock_client.search_in_book.assert_not_awaited()
