"""
Tool executor — dispatches Claude's tool calls to SefariaClient methods.

This is the bridge between the Claude Agent SDK and the Sefaria API:

    Claude decides to call a tool (e.g. "get_text")
    → SDK invokes our MCP handler (in claude_service._build_sdk_tools)
    → handler calls SefariaToolExecutor.execute(tool_name, tool_input)
    → _dispatch routes to the matching SefariaClient method
    → result is wrapped in ToolResult and returned to the SDK
"""

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from typing import Any

import httpx

from .catalog_service import CatalogService
from .contracts import MessageContext
from .sefaria_client import SefariaClient
from .tool_schemas import MAX_REFS_PER_VALIDATION, MAX_RESULTS

logger = logging.getLogger("chat.agent")

#: Time the name-API lookup behind a bad-ref hint may take before the hint goes out without it.
REF_REPAIR_LOOKUP_TIMEOUT_S = 3.0
#: Wording in Sefaria's error body that says the ref itself is unknown or invalid.
UNKNOWN_REF_ERROR_RE = re.compile(
    r"unknown|invalid|bad ref|couldn.t understand|could not (?:find|understand)|not a valid"
    r"|no such|not found|(?:does not|doesn.t) exist",
    re.IGNORECASE,
)

# Bounds for the validate_response_links tool. Generous for a real answer, which
# rarely carries more than a few dozen links.
MAX_VALIDATED_RESPONSE_CHARS = 100_000
MAX_VALIDATED_LINKS = 50

# Chatbot path only: the most characters of one tool result handed to the model.
# Claude Code spills results over about 50k characters to a file and the model then
# pages through it with built-in tools; staying well under that avoids the loop.
MAX_TOOL_RESULT_CHARS = 20_000

# Chatbot path only: semantic_search keeps the top hits, each with a short excerpt.
SEMANTIC_RESULT_LIMIT = 10
SEMANTIC_EXCERPT_CHARS = 300

# Tools that return text or links for one ref and can balloon when the ref is a whole book.
BOOK_LEVEL_REF_TOOLS = {
    "get_text": "reference",
    "get_links_between_texts": "reference",
    "get_english_translations": "reference",
}


def _trim_semantic_results(found: Any) -> Any:
    """Keep the top hits and cut each text to a short excerpt (chatbot path)."""
    if isinstance(found, dict) and isinstance(found.get("results"), list):
        return {**found, "results": _trim_semantic_results(found["results"])}
    if not isinstance(found, list):
        return found
    trimmed = []
    for hit in found[:SEMANTIC_RESULT_LIMIT]:
        if isinstance(hit, dict) and isinstance(hit.get("text"), str):
            text = hit["text"]
            if len(text) > SEMANTIC_EXCERPT_CHARS:
                hit = {**hit, "text": text[:SEMANTIC_EXCERPT_CHARS] + "..."}
        trimmed.append(hit)
    return trimmed


@dataclass
class ToolResult:
    """Normalized result returned to the SDK. Content is always a list of
    Anthropic-style content blocks (e.g. [{"type": "text", "text": "..."}]).
    """

    content: list[dict[str, Any]]
    is_error: bool = False


class SefariaToolExecutor:
    """Routes tool calls to SefariaClient methods and normalizes results.

    Stateless except for the shared SefariaClient (HTTP connection pool).

    With ``bound_results=True`` (the chatbot path) results are compact JSON capped at
    ``MAX_TOOL_RESULT_CHARS``, book-level refs are refused and Sefaria's error body is
    passed through. The public MCP server keeps the default, so its results are unchanged.
    """

    def __init__(self, client: SefariaClient | None = None, bound_results: bool = False):
        self.client = client or SefariaClient()
        self.bound_results = bound_results
        self.catalog_service = CatalogService(self.client)

    def set_message_context(self, context: MessageContext) -> None:
        """Propagate per-request auth context to the Sefaria client."""
        self.client.set_user_session(context.sefaria_user_id, context.encrypted_user_token)

    async def execute(self, tool_name: str, tool_input: dict[str, Any]) -> ToolResult:
        """Execute a tool by name. Errors are caught and returned as ToolResult(is_error=True)."""
        try:
            if self.bound_results:
                refusal = await self._book_level_refusal(tool_name, tool_input)
                if refusal:
                    return self._wrap_error(refusal)
            result = await self._dispatch(tool_name, tool_input)
            return self._wrap(result, tool_name, tool_input)
        except Exception as e:
            logger.error(f"Tool execution error for {tool_name}: {e}")
            message = self._error_message(e)
            if self._is_bad_ref_error(tool_name, tool_input, e):
                message += await self._ref_repair_hint(
                    tool_input[BOOK_LEVEL_REF_TOOLS[tool_name]], message
                )
            return self._wrap_error(message)

    def _is_bad_ref_error(
        self, tool_name: str, tool_input: dict[str, Any], error: Exception
    ) -> bool:
        return (
            self.bound_results
            and tool_name in BOOK_LEVEL_REF_TOOLS
            and bool(tool_input.get(BOOK_LEVEL_REF_TOOLS[tool_name]))
            and isinstance(error, httpx.HTTPStatusError)
            and error.response.status_code in (400, 404)
        )

    async def _ref_repair_hint(self, ref: str, error_text: str = "") -> str:
        """Up to three titles or refs from Sefaria's name API for a ref that failed (one lookup).

        The hint says the reference "does not exist in that form" only when Sefaria's own
        error says the ref is unknown or invalid; any other 400/404 gets a neutral hint.
        The name-API lookup has a short budget and the hint goes out without it on a timeout.
        """
        title = " ".join(t for t in str(ref).split() if not any(c.isdigit() for c in t))
        suggestions: list[str] = []
        if title:
            try:
                found = await asyncio.wait_for(
                    self.client.clarify_name_argument(title, 3), REF_REPAIR_LOOKUP_TIMEOUT_S
                )
                if isinstance(found, dict) and not found.get("is_ref"):
                    completions = found.get("completions")
                    suggestions = [c for c in (completions or []) if isinstance(c, str) and c][:3]
            except (httpx.HTTPError, ValueError, TimeoutError) as e:  # best effort
                logger.warning("Ref repair lookup failed for %r: %s", title, e)
        if UNKNOWN_REF_ERROR_RE.search(error_text):
            hint = "\nThis reference does not exist in that form; "
        else:
            hint = "\nThe lookup failed for this reference; "
        if suggestions:
            hint += "try one of the suggestions, or search_in_book/clarify_name_argument."
            return "\nSuggestions: " + "; ".join(suggestions) + hint
        return hint + "try search_in_book/clarify_name_argument."

    def _error_message(self, error: Exception) -> str:
        """The error text for the model; on the chatbot path, Sefaria's own error body."""
        if self.bound_results and isinstance(error, httpx.HTTPStatusError):
            body = error.response.text.strip()
            if body:
                try:
                    parsed = json.loads(body)
                    if isinstance(parsed, dict) and parsed.get("error"):
                        body = str(parsed["error"])
                except ValueError:
                    pass
                return f"Sefaria returned HTTP {error.response.status_code}: {body[:2000]}"
        return str(error)

    async def _book_level_refusal(self, tool_name: str, tool_input: dict[str, Any]) -> str | None:
        """An error for a ref that names a whole book, which Sefaria answers with megabytes."""
        arg_name = BOOK_LEVEL_REF_TOOLS.get(tool_name)
        ref = tool_input.get(arg_name) if arg_name else None
        if not ref:
            return None
        resolved = await self.client.resolve_ref(ref)
        if resolved and _is_book_level(resolved) and await self._is_multi_chapter(resolved):
            return (
                f'"{ref}" names a whole book ("{resolved.get("en") or ref}"), which is too large '
                "to fetch. Ask for a specific chapter, daf or section (for example "
                '"Genesis 1" or "Berakhot 2a"); use catalog_get_node to see how the book is divided.'
            )
        return None

    async def _is_multi_chapter(self, resolved: dict[str, Any]) -> bool:
        """True only when a probe clearly shows a multi-chapter book, such as Genesis or Berakhot.

        Sefaria reads a number after a one-chapter book's name as a verse of chapter 1, so
        "Obadiah 2" resolves to "Obadiah.1.2" while "Genesis 2" resolves to "Genesis.2" and
        "Berakhot 2" to "Berakhot.2a". A named node inside a larger text ("Pesach Haggadah,
        Kadesh", "Ramban on Genesis, Introduction") has a comma in its title and cannot be
        told apart from a chapter that way, and a probe that does not resolve to
        "<book>.<one section>" shows nothing. In those cases the ref is not refused: the
        result cap already bounds what a fetch can return.
        """
        title = resolved.get("en") or ""
        base = resolved.get("url_ref") or ""
        if not title or "," in title or not base:
            return False
        probe = await self.client.resolve_ref(f"{title} 2")
        url = (probe or {}).get("url_ref") or ""
        return url.startswith(base + ".") and "." not in url[len(base) + 1 :]

    async def _validate_response_links(self, response_text: str) -> dict[str, Any]:
        """Check a draft response's links, as a tool the agent can call itself.

        The hosted agent runs this validation after the fact and asks for a
        repair. Exposing it as a tool lets an agent we do not orchestrate — one
        running on someone's own machine against the MCP server — check its own
        draft before sending it.
        """
        from .response_link_validator import ResponseLinkValidator, extract_hrefs

        # Each distinct link can cost a Sefaria API call, and on the public MCP server
        # the draft comes from anyone, so bound both the input and the fan-out. The
        # draft is parsed once, in linear time, with every link form a client might
        # render (not only the ones our own widget does).
        if len(response_text) > MAX_VALIDATED_RESPONSE_CHARS:
            raise ValueError(
                f"Response is too long to check (over {MAX_VALIDATED_RESPONSE_CHARS:,} characters)"
            )
        hrefs = extract_hrefs(response_text, all_forms=True)
        if len(hrefs) > MAX_VALIDATED_LINKS:
            raise ValueError(
                f"Response has more than {MAX_VALIDATED_LINKS} distinct links; check it in parts"
            )

        result = await ResponseLinkValidator(self.client).validate_hrefs(hrefs)
        report = {
            "safe_to_send": result.is_valid,
            "links_checked": len(hrefs),
            "issues": [{"link": issue.href, "problem": issue.reason} for issue in result.issues],
        }
        if self.bound_results:
            # On the chatbot path the tool reports honestly: an unverifiable link is not
            # "safe", and the caller sees which ones were not verified.
            report["safe_to_send"] = result.grounded
            report["unverified"] = result.unverified
        else:
            # The public MCP server stays fail-closed, as it always was: a link that could
            # not be checked because Sefaria was unreachable is an issue, not a pass.
            report["issues"].extend(
                {
                    "link": href,
                    "problem": "Could not validate Sefaria text ref: Sefaria unreachable",
                }
                for href in result.unverified
            )
            report["safe_to_send"] = result.grounded
        return report

    async def _dispatch(self, tool_name: str, input_data: dict[str, Any]) -> Any:
        """Route a tool call to the corresponding SefariaClient method."""

        if tool_name == "get_text":
            return await self.client.get_text(input_data["reference"])

        elif tool_name == "specific_keyword_search":
            return await self.client.text_search(
                input_data["query"], input_data.get("filters"), _bounded(input_data, "size", 10)
            )

        elif tool_name == "get_current_calendar":
            return await self.client.get_current_calendar()

        elif tool_name == "semantic_search":
            if self.bound_results:
                found = await self.client.semantic_search(
                    input_data["query"], None, SEMANTIC_RESULT_LIMIT, include_linked_refs=False
                )
                return _trim_semantic_results(found)
            return await self.client.semantic_search(input_data["query"], None, 10)

        elif tool_name == "get_links_between_texts":
            category = input_data.get("category")
            if category is None:
                return await self.client.get_links_between_texts(
                    input_data["reference"],
                    input_data.get("with_text", "0"),
                )
            return await self.client.get_links_between_texts(
                input_data["reference"],
                input_data.get("with_text", "0"),
                category,
            )

        elif tool_name == "search_in_book":
            book_name = input_data.get("book_name") or input_data.get("book_title")
            if not book_name:
                raise ValueError("search_in_book requires book_name (the book's English title)")
            return await self.client.search_in_book(
                input_data["query"], book_name, _bounded(input_data, "size", 10)
            )

        elif tool_name == "search_in_dictionaries":
            return await self.client.search_in_dictionaries(input_data["query"])

        elif tool_name == "get_english_translations":
            return await self.client.get_english_translations(input_data["reference"])

        elif tool_name == "validate_refs":
            # Duplicates cost a call each for no answer; clamp for callers that skip
            # schema validation.
            refs = list(dict.fromkeys(input_data["refs"]))[:MAX_REFS_PER_VALIDATION]
            return await self.client.validate_refs(refs)

        elif tool_name == "validate_response_links":
            return await self._validate_response_links(input_data["response"])

        elif tool_name == "get_topic_details":
            return await self.client.get_topic_details(
                input_data["topic_slug"],
                input_data.get("with_links", False),
                input_data.get("with_refs", False),
            )

        elif tool_name == "clarify_name_argument":
            return await self.client.clarify_name_argument(
                input_data["name"],
                _bounded(input_data, "limit", None),
                input_data.get("type_filter"),
            )

        elif tool_name == "clarify_search_path_filter":
            filter_path = await self.client.clarify_search_path_filter(input_data["book_name"])
            return {"filter_path": filter_path}

        elif tool_name == "catalog_get_node":
            return await self.catalog_service.get_node(
                input_data["identifier"],
                identifier_type=input_data.get("identifier_type", "path"),
                child_limit=input_data.get("child_limit", 20),
            )

        elif tool_name == "catalog_get_children":
            return await self.catalog_service.get_children(
                input_data["path"],
                child_type=input_data.get("child_type", "all"),
                limit=_bounded(input_data, "limit", 50),
                offset=max(0, int(input_data.get("offset", 0))),
            )

        elif tool_name == "catalog_search":
            return await self.catalog_service.search(
                input_data["query"],
                node_type=input_data.get("node_type", "any"),
                category_path=input_data.get("category_path"),
                limit=_bounded(input_data, "limit", 10),
            )

        elif tool_name == "catalog_query":
            return await self.catalog_service.query(
                node_type=input_data.get("node_type", "any"),
                filters=input_data.get("filters"),
                select=input_data.get("select"),
                limit=_bounded(input_data, "limit", 20),
                offset=max(0, int(input_data.get("offset", 0))),
            )

        elif tool_name == "get_available_manuscripts":
            return await self.client.get_available_manuscripts(input_data["reference"])

        elif tool_name == "get_manuscript_image":
            return await self.client.get_manuscript_image(
                input_data["image_url"], input_data.get("manuscript_title")
            )

        elif tool_name == "search_user_source_sheets":
            return await self.client.search_user_source_sheets(
                input_data.get("query"), _bounded(input_data, "limit", 10)
            )

        elif tool_name == "get_source_sheet":
            return await self.client.get_source_sheet(input_data["sheet_id"])

        elif tool_name == "create_source_sheet":
            return await self.client.create_source_sheet(
                input_data["title"],
                input_data.get("summary", ""),
                input_data["sources"],
            )

        elif tool_name == "update_source_sheet":
            return await self.client.update_source_sheet(
                input_data["sheet_id"],
                title=input_data.get("title"),
                summary=input_data.get("summary"),
                sources=input_data.get("sources"),
            )

        elif tool_name == "list_topic_prompts":
            filters = {k: v for k, v in input_data.items() if k != "limit"}
            return await self.client.list_topic_prompts(
                **filters, limit=_bounded(input_data, "limit", 25)
            )

        elif tool_name == "update_topic_prompt":
            fields = {k: v for k, v in input_data.items() if k != "id"}
            return await self.client.update_topic_prompt(input_data["id"], fields)

        else:
            raise ValueError(f"Unknown tool: {tool_name}")

    # -------------------------------------------------------------------
    # Result normalization
    # -------------------------------------------------------------------

    def _wrap(
        self, payload: Any, tool_name: str = "", tool_input: dict[str, Any] | None = None
    ) -> ToolResult:
        """Wrap a successful result as a text content block.
        Dicts/lists are JSON-serialized so Claude can read them.
        """
        if isinstance(payload, str):
            text = payload
        elif self.bound_results:
            text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        else:
            text = json.dumps(payload, indent=2, ensure_ascii=False)

        if self.bound_results and len(text) > MAX_TOOL_RESULT_CHARS:
            text = _truncate_result(text, tool_name, tool_input or {})

        return ToolResult(content=[{"type": "text", "text": text}], is_error=False)

    def _wrap_error(self, message: str) -> ToolResult:
        """Wrap an error as a JSON content block with is_error=True."""
        return ToolResult(
            content=[{"type": "text", "text": json.dumps({"error": message})}], is_error=True
        )


def _is_book_level(resolved: dict[str, Any]) -> bool:
    """True when a resolved ref has no section: no dotted section in its URL form and no digit."""
    url_ref = resolved.get("url_ref") or ""
    normalized = resolved.get("en") or ""
    return bool(url_ref) and "." not in url_ref and not any(c.isdigit() for c in normalized)


def _truncate_result(text: str, tool_name: str, tool_input: dict[str, Any]) -> str:
    """Cut a result at the cap and say so loudly, with how to continue."""
    ref = next(
        (tool_input[k] for k in ("reference", "book_name", "query") if tool_input.get(k)), ""
    )
    if tool_name in BOOK_LEVEL_REF_TOOLS and ref:
        how = (
            f'Continue by calling {tool_name} again with a narrower or the next ref than "{ref}" '
            f"(a smaller range, or the following section); {MAX_TOOL_RESULT_CHARS:,} characters "
            "were shown from the start."
        )
    else:
        how = "Narrow the query, add a filter or lower size to get the rest."
    marker = (
        f"\n\n[TRUNCATED: this result was {len(text):,} characters and was cut at "
        f"{MAX_TOOL_RESULT_CHARS:,}. Content after this point is missing. {how}]"
    )
    return text[:MAX_TOOL_RESULT_CHARS] + marker


def _bounded(input_data: dict[str, Any], key: str, default: int | None) -> int | None:
    """A size/limit argument clamped to 1..MAX_RESULTS, or ``default`` when absent."""
    value = input_data.get(key)
    if value is None:
        return default
    return max(1, min(int(value), MAX_RESULTS))


# ---------------------------------------------------------------------------
# Ref resolution — maps ref-bearing tools to their ref argument name
# ---------------------------------------------------------------------------

# Tools whose named arg is a Sefaria ref (resolved via /api/ref for the trail link).
REF_TOOL_ARG = {
    "get_text": "reference",
    "get_links_between_texts": "reference",
    "get_available_manuscripts": "reference",
    "get_english_translations": "reference",
}


async def resolve_tool_ref(client, tool_name: str, tool_input: dict) -> dict | None:
    """Resolve the ref arg of a ref-bearing tool to {is_ref, url_ref, en, he}, or None."""
    arg_name = REF_TOOL_ARG.get(tool_name)
    if not arg_name:
        return None
    ref = tool_input.get(arg_name)
    if not ref:
        return None
    return await client.resolve_ref(ref)


# ---------------------------------------------------------------------------
# Human-readable tool call descriptions (used for SSE progress events)
# ---------------------------------------------------------------------------


def describe_tool_call(tool_name: str, tool_input: dict[str, Any]) -> str:
    """Generate a short label like 'Searching texts for "shabbat"' for the frontend."""

    def q(v: Any, max_len: int = 140) -> str:
        if isinstance(v, str):
            return f'"{v[:max_len]}{"…" if len(v) > max_len else ""}"'
        try:
            s = json.dumps(v)
            return s[:max_len] + ("…" if len(s) > max_len else "")
        except Exception:
            return "[unserializable]"

    descriptions = {
        "specific_keyword_search": lambda: (
            f"Searching texts for {q(tool_input.get('query'))}"
            + (f" in {q(tool_input.get('filters'))}" if tool_input.get("filters") else "")
        ),
        "semantic_search": lambda: f"Semantic search for {q(tool_input.get('query'))}",
        "search_in_book": lambda: (
            f"Searching in {q(tool_input.get('book_name') or tool_input.get('book_title'))} for {q(tool_input.get('query'))}"
        ),
        "search_in_dictionaries": lambda: (
            f"Searching dictionaries for {q(tool_input.get('query'))}"
        ),
        "get_text": lambda: f"Fetching text {q(tool_input.get('reference'))}",
        "validate_refs": lambda: f"Validating refs {q(tool_input.get('refs'))}",
        "get_links_between_texts": lambda: f"Finding links from {q(tool_input.get('reference'))}",
        "get_topic_details": lambda: f"Loading topic details for {q(tool_input.get('topic_slug'))}",
        "get_current_calendar": lambda: "Fetching current Jewish calendar",
        "clarify_name_argument": lambda: f"Clarifying name {q(tool_input.get('name'))}",
        "clarify_search_path_filter": lambda: (
            f"Resolving book filter for {q(tool_input.get('book_name'))}"
        ),
        "catalog_get_node": lambda: f"Loading catalog node for {q(tool_input.get('identifier'))}",
        "catalog_get_children": lambda: f"Loading catalog children for {q(tool_input.get('path'))}",
        "catalog_search": lambda: f"Searching catalog for {q(tool_input.get('query'))}",
        "catalog_query": lambda: "Querying cached catalog metadata",
        "get_available_manuscripts": lambda: (
            f"Checking available manuscripts for {q(tool_input.get('reference'))}"
        ),
        "get_manuscript_image": lambda: "Downloading manuscript image",
        "get_english_translations": lambda: (
            f"Getting English translations for {q(tool_input.get('reference'))}"
        ),
        "search_user_source_sheets": lambda: (
            "Searching the user's source sheets"
            + (f" for {q(tool_input.get('query'))}" if tool_input.get("query") else "")
        ),
        "get_source_sheet": lambda: f"Loading source sheet {q(tool_input.get('sheet_id'))}",
        "create_source_sheet": lambda: f"Creating source sheet {q(tool_input.get('title'))}",
        "update_source_sheet": lambda: f"Updating source sheet {q(tool_input.get('sheet_id'))}",
        "list_topic_prompts": lambda: "Listing topic prompts",
        "update_topic_prompt": lambda: f"Updating topic prompt {q(tool_input.get('id'))}",
    }

    if tool_name in descriptions:
        return descriptions[tool_name]()

    return f"Running tool {q(tool_name)} with {q(tool_input, 220)}"
