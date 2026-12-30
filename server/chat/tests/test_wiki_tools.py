"""The Wiki for Torah tools on /mcp and /mcp/user.

Sefaria (which gives the wiki token) and the wiki are one httpx MockTransport that records what
each receives, so these tests pin which credential goes to which host.
"""

# ruff: noqa: F811  (pytest fixtures imported from the sign-in tests)

from __future__ import annotations

import functools
import json

import httpx
import pytest

from chat.tests.test_mcp_user_server import (  # noqa: F401
    INIT,
    ISSUER,
    TOKEN_SECRET,
    access_token,
    executor,
    http,
    rpc,
    user_auth_env,
)
from chat.V2.agent import sefaria_client as sefaria_client_module
from chat.V2.agent import tool_schemas
from mcp_auth import sefaria_tokens

WIKI = "https://wiki.test"
SEFARIA = "https://sefaria.test"
WIKI_JWT = "wiki.jwt.value"
SKILL_ID = "5b0c2f4e-7a51-4a57-9d0e-0d6b1f1f2a01"
FINDING_ID = "5b0c2f4e-7a51-4a57-9d0e-0d6b1f1f2a02"

PUBLIC_WIKI_TOOLS = {"search_shared_findings", "get_shared_skills"}
USER_WIKI_TOOLS = {
    "list_my_skills",
    "get_skill",
    "save_skill",
    "update_skill",
    "delete_skill",
    "list_my_findings",
    "get_finding",
    "save_finding",
    "update_finding",
    "delete_finding",
}
FINDING = {
    "skill_id": SKILL_ID,
    "title": "A beginning",
    "conclusion": "The verse is a heading.",
    "sources": [{"ref": "Genesis 1:1", "role": "anchor"}],
}


class Upstream:
    """Sefaria and the wiki. ``wiki`` answers wiki calls; ``token`` answers the token call."""

    def __init__(self):
        self.seen: list[httpx.Request] = []
        self.token = lambda request: httpx.Response(200, json={"token": WIKI_JWT, "expires_at": 1})
        self.wiki = lambda request: httpx.Response(200, json={"items": [], "nextCursor": None})

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        if request.url.host == "sefaria.test":
            return self.token(request)
        assert request.url.host == "wiki.test", request.url
        return self.wiki(request)

    def to(self, host: str) -> list[httpx.Request]:
        return [r for r in self.seen if r.url.host == host]


@pytest.fixture
def upstream(monkeypatch):
    fake = Upstream()
    monkeypatch.setenv("WIKI_API_URL", WIKI)
    monkeypatch.setenv("SEFARIA_API_BASE_URL", SEFARIA)
    monkeypatch.setattr(
        sefaria_client_module.httpx,
        "AsyncClient",
        functools.partial(httpx.AsyncClient, transport=httpx.MockTransport(fake.handler)),
    )
    return fake


async def call(executor, name, arguments, token="signed-in", path="/mcp/user"):
    token = access_token(user_id=42, scope="sheets wiki") if token == "signed-in" else token
    async with http(executor) as client:
        _, body = await rpc(
            client, "tools/call", {"name": name, "arguments": arguments}, token=token, path=path
        )
    if "error" in body:
        return True, body["error"]["message"]
    return bool(body["result"].get("isError")), body["result"]["content"][0]["text"]


async def tool_names(executor, token=None, path="/mcp/user"):
    async with http(executor) as client:
        _, body = await rpc(client, "tools/list", {}, token=token, path=path)
    return {t["name"] for t in body["result"]["tools"]}


# --- Which tools are served, and to whom -----------------------------------------------------


@pytest.mark.parametrize(
    "value", [None, "", "not a url", "ftp://wiki.test", "https://wiki.test/v1"]
)
async def test_without_a_valid_wiki_address_nothing_changes(executor, monkeypatch, value):
    if value is None:
        monkeypatch.delenv("WIKI_API_URL", raising=False)
    else:
        monkeypatch.setenv("WIKI_API_URL", value)
    token = access_token(scope="sheets wiki")
    names = await tool_names(executor, token) | await tool_names(executor, path="/mcp")
    assert not names & (PUBLIC_WIKI_TOOLS | USER_WIKI_TOOLS)
    async with http(executor) as client:
        response, _ = await rpc(client, "initialize", INIT)
    assert 'scope="sheets"' in response.headers["www-authenticate"]


async def test_public_endpoint_serves_only_the_shared_list(executor, upstream):
    names = await tool_names(executor, path="/mcp")
    assert PUBLIC_WIKI_TOOLS <= names
    assert not USER_WIKI_TOOLS & names


async def test_personal_tools_need_the_wiki_permission(executor, upstream):
    assert not USER_WIKI_TOOLS & await tool_names(executor, access_token(scope="sheets"))
    assert USER_WIKI_TOOLS <= await tool_names(executor, access_token(scope="sheets wiki"))
    is_error, _ = await call(executor, "save_finding", FINDING, token=access_token(scope="sheets"))
    assert is_error
    assert not upstream.seen


async def test_sign_in_challenge_asks_for_the_wiki_permission(executor, upstream):
    async with http(executor) as client:
        response, _ = await rpc(client, "initialize", INIT)
        metadata = await client.get(
            "/.well-known/oauth-protected-resource/mcp/user", headers={"Host": "chat.test"}
        )
    assert 'scope="sheets wiki"' in response.headers["www-authenticate"]
    assert metadata.json()["scopes_supported"] == ["sheets", "wiki"]
    assert metadata.json()["authorization_servers"] == [ISSUER]


def test_the_library_assistant_has_no_wiki_tools():
    agent = {t["name"] for t in tool_schemas.get_tools_for_labs(labs=True)}
    assert not agent & (PUBLIC_WIKI_TOOLS | USER_WIKI_TOOLS)


# --- Credentials -----------------------------------------------------------------------------


async def test_a_personal_call_trades_the_mcp_token_for_a_wiki_token(executor, upstream):
    is_error, text = await call(executor, "list_my_skills", {})
    assert not is_error, text
    [exchange] = upstream.to("sefaria.test")
    assert (exchange.method, exchange.url.path) == ("POST", "/api/wiki/token")
    sent = exchange.headers["x-session-id"]
    assert sefaria_tokens.user_id_from(sent, TOKEN_SECRET, aud=sefaria_tokens.API_AUDIENCE) == 42
    [request] = upstream.to("wiki.test")
    assert (request.method, request.url.path) == ("GET", "/v1/me/library")
    assert request.headers["authorization"] == f"Bearer {WIKI_JWT}"


async def test_the_wiki_never_sees_sefaria_credentials(executor, upstream, monkeypatch):
    monkeypatch.setenv("MCP_SEFARIA_API_KEY", "sfr_mcpkey123")
    await call(executor, "list_my_skills", {})
    await call(executor, "get_shared_skills", {}, token=None, path="/mcp")
    assert len(upstream.to("wiki.test")) == 2
    for request in upstream.to("wiki.test"):
        assert "x-session-id" not in request.headers
        assert "x-api-key" not in request.headers


async def test_shared_reads_send_no_token(executor, upstream):
    is_error, _ = await call(
        executor, "search_shared_findings", {"reference": "Genesis 1:1"}, token=None, path="/mcp"
    )
    assert not is_error
    assert not upstream.to("sefaria.test")
    [request] = upstream.seen
    assert request.url.raw_path == b"/v1/findings/ref/Genesis%201%3A1?limit=10"
    assert "authorization" not in request.headers


@pytest.mark.parametrize(
    ("status", "expected"), [(401, "reconnect"), (429, "minute"), (503, "not available")]
)
async def test_a_refused_token_is_explained_and_nothing_is_sent(
    executor, upstream, status, expected
):
    upstream.token = lambda request: httpx.Response(status, json={"error": "secret-detail"})
    is_error, text = await call(executor, "save_finding", FINDING)
    assert is_error and expected in text and "secret-detail" not in text
    assert not upstream.to("wiki.test")


async def test_a_redirect_is_never_followed(executor, upstream):
    upstream.wiki = lambda request: httpx.Response(302, headers={"location": "https://evil.test/"})
    is_error, _ = await call(executor, "list_my_skills", {})
    assert is_error
    assert {r.url.host for r in upstream.seen} == {"sefaria.test", "wiki.test"}


# --- What each tool sends --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "arguments", "method", "target", "body"),
    [
        ("get_skill", {"skill_id": SKILL_ID}, "GET", f"/v1/skills/{SKILL_ID}", None),
        (
            "save_skill",
            {"name": "close-reading", "description": "Reads slowly.", "skill_md": "# Read"},
            "POST",
            "/v1/skills",
            {"name": "close-reading", "description": "Reads slowly.", "text": "# Read"},
        ),
        (
            "update_skill",
            {"skill_id": SKILL_ID, "skill_md": "# Again"},
            "PATCH",
            f"/v1/skills/{SKILL_ID}",
            {"text": "# Again"},
        ),
        ("delete_skill", {"skill_id": SKILL_ID}, "DELETE", f"/v1/skills/{SKILL_ID}", None),
        (
            "delete_skill",
            {"skill_id": SKILL_ID, "with_findings": True},
            "DELETE",
            f"/v1/skills/{SKILL_ID}?withFindings=true",
            None,
        ),
        (
            "list_my_findings",
            {"skill_id": SKILL_ID, "book": "Genesis", "limit": 5, "cursor": "abc"},
            "GET",
            f"/v1/me/findings?limit=5&cursor=abc&skill={SKILL_ID}&book=Genesis",
            None,
        ),
        ("get_finding", {"finding_id": FINDING_ID}, "GET", f"/v1/findings/{FINDING_ID}", None),
        (
            "save_finding",
            FINDING,
            "POST",
            "/v1/findings",
            {
                "skillId": SKILL_ID,
                "title": FINDING["title"],
                "conclusion": FINDING["conclusion"],
                "sources": FINDING["sources"],
            },
        ),
        (
            "update_finding",
            {"finding_id": FINDING_ID, "revision": 3, "title": "New"},
            "PATCH",
            f"/v1/findings/{FINDING_ID}",
            {"revision": 3, "title": "New"},
        ),
        (
            "delete_finding",
            {"finding_id": FINDING_ID},
            "DELETE",
            f"/v1/findings/{FINDING_ID}",
            None,
        ),
    ],
)
async def test_each_tool_makes_its_wiki_call(
    executor, upstream, name, arguments, method, target, body
):
    upstream.wiki = lambda request: (
        httpx.Response(204) if request.method == "DELETE" else httpx.Response(200, json={"id": "x"})
    )
    is_error, text = await call(executor, name, arguments)
    assert not is_error, text
    [request] = upstream.to("wiki.test")
    assert (request.method, request.url.raw_path.decode()) == (method, target)
    assert (json.loads(request.content) if request.content else None) == body
    assert ("idempotency-key" in request.headers) == (method == "POST")
    if method == "DELETE":
        assert "30 days" in text


@pytest.mark.parametrize("bad", ["../../internal/people/lookup", "x", SKILL_ID + "/visibility", ""])
async def test_an_id_that_is_not_an_id_is_refused_before_any_call(executor, upstream, bad):
    is_error, text = await call(executor, "delete_skill", {"skill_id": bad})
    assert is_error and "Invalid arguments" in text
    assert not upstream.seen


async def test_the_shared_skill_list_leaves_out_the_long_text(executor, upstream):
    skill = {"id": SKILL_ID, "name": "close-reading", "text": "# LONG", "contentHash": "f" * 64}
    upstream.wiki = lambda request: httpx.Response(
        200, json=skill if SKILL_ID in request.url.path else {"items": [skill], "nextCursor": None}
    )
    _, listed = await call(executor, "get_shared_skills", {}, token=None, path="/mcp")
    _, one = await call(
        executor, "get_shared_skills", {"skill_id": SKILL_ID}, token=None, path="/mcp"
    )
    assert "close-reading" in listed and "# LONG" not in listed
    assert "# LONG" in one


# --- Failures --------------------------------------------------------------------------------


async def test_a_save_that_got_no_answer_is_retried_once_with_the_same_key(executor, upstream):
    answers = iter([httpx.ReadTimeout("slow"), httpx.Response(201, json={"id": FINDING_ID})])

    def wiki(request):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    upstream.wiki = wiki
    is_error, text = await call(executor, "save_finding", FINDING)
    assert not is_error and FINDING_ID in text
    first, second = upstream.to("wiki.test")
    assert first.headers["idempotency-key"] == second.headers["idempotency-key"]


async def test_two_saves_use_different_keys(executor, upstream):
    for _ in range(2):
        await call(executor, "save_finding", FINDING)
    first, second = upstream.to("wiki.test")
    assert first.headers["idempotency-key"] != second.headers["idempotency-key"]


async def test_an_edit_that_got_no_answer_is_not_retried(executor, upstream):
    def wiki(request):
        raise httpx.ReadTimeout("slow")

    upstream.wiki = wiki
    is_error, text = await call(
        executor, "update_finding", {"finding_id": FINDING_ID, "revision": 1, "title": "New"}
    )
    assert is_error and "may or may not" in text
    assert len(upstream.to("wiki.test")) == 1


async def test_the_wikis_own_reason_reaches_the_user(executor, upstream):
    upstream.wiki = lambda request: httpx.Response(
        409,
        json={"error": {"code": "conflict", "message": "You already have a skill of this name."}},
    )
    is_error, text = await call(
        executor, "save_skill", {"name": "a", "description": "b", "skill_md": "c"}
    )
    assert is_error and "You already have a skill of this name." in text


async def test_an_answer_that_is_not_json_is_an_error(executor, upstream):
    upstream.wiki = lambda request: httpx.Response(200, text="<html>")
    is_error, text = await call(executor, "list_my_skills", {})
    assert is_error and "<html>" not in text


async def test_no_token_or_content_is_logged(executor, upstream, caplog):
    caplog.set_level("DEBUG")
    upstream.wiki = lambda request: httpx.Response(500, json={"error": {"message": "x"}})
    await call(executor, "save_finding", FINDING)
    assert WIKI_JWT not in caplog.text
    assert FINDING["conclusion"] not in caplog.text
    assert upstream.to("sefaria.test")[0].headers["x-session-id"] not in caplog.text


@pytest.mark.parametrize("reference", [".", ".."])
async def test_a_reference_of_only_dots_cannot_change_the_path(executor, upstream, reference):
    # httpx resolves dot segments, and quote() leaves dots alone.
    is_error, text = await call(
        executor, "search_shared_findings", {"reference": reference}, token=None, path="/mcp"
    )
    assert is_error and "Invalid arguments" in text
    assert not upstream.seen
