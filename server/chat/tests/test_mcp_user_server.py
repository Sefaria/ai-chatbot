"""The signed-in MCP endpoint, /mcp/user: OAuth resource server plus per-user sheet tools.

Access tokens are minted here the way the Django authorization server (mcp_auth) mints
them, and Sefaria is replaced by an httpx MockTransport that records what it receives.
"""

from __future__ import annotations

import asyncio
import functools
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from chat.V2.agent import sefaria_client as sefaria_client_module
from chat.V2.agent import tool_schemas
from chat.V2.agent.tool_executor import SefariaToolExecutor
from mcp_auth import access_tokens, sefaria_tokens
from mcp_server.app import build_app, user_auth_settings

ISSUER = "https://chat.test"
RESOURCE = f"{ISSUER}/mcp/user"
ADMIN_RESOURCE = f"{ISSUER}/mcp/admin"
TOKEN_SECRET = "test-mcp-token-secret"
SIGNING_KEY = "test-signing-key-" + "x" * 32
HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-06-18",
    "Host": "chat.test",
}


@pytest.fixture(autouse=True)
def user_auth_env(monkeypatch):
    monkeypatch.setenv("MCP_TOKEN_SECRET", TOKEN_SECRET)
    monkeypatch.setenv("MCP_OAUTH_SIGNING_KEY", SIGNING_KEY)
    monkeypatch.setenv("MCP_OAUTH_ISSUER", ISSUER)
    monkeypatch.setenv("SEFARIA_MCP_ALLOWED_HOSTS", "chat.test")


@pytest.fixture
def executor():
    client = MagicMock()
    client.get_text = AsyncMock(return_value={"versions": [{"text": "In the beginning"}]})
    return SefariaToolExecutor(client=client)


@pytest.fixture
def sefaria(monkeypatch):
    """Stand-in for the Sefaria API; records each request the per-user clients make."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.startswith("/api/sheets/user/"):
            return httpx.Response(200, json={"sheets": [{"id": 1, "title": "Mine"}]})
        if request.url.path == "/api/admin/topic-prompts":
            return httpx.Response(200, json={"results": [{"id": "p1"}], "next_cursor": None})
        if request.url.path == "/api/admin/topic-prompts/stale":
            return httpx.Response(
                409, json={"error": "Version conflict.", "current": {"version": "v2"}}
            )
        if request.url.path.startswith("/api/admin/topic-prompts/"):
            return httpx.Response(200, json={"result": {"id": "p1"}, "dry_run": False})
        return httpx.Response(200, json={})

    monkeypatch.setattr(
        sefaria_client_module.httpx,
        "AsyncClient",
        functools.partial(httpx.AsyncClient, transport=httpx.MockTransport(handler)),
    )
    return seen


def access_token(user_id: int = 42, **overrides) -> str:
    options = {
        "signing_key": SIGNING_KEY,
        "issuer": ISSUER,
        "audience": RESOURCE,
        "grant_id": "grant-1",
        "sefaria_user_id": user_id,
        "client_id": "client-1",
        **overrides,
    }
    return access_tokens.issue(**options)


@asynccontextmanager
async def http(executor):
    app = build_app(executor)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://chat.test") as client:
            yield client


async def rpc(client, method, params=None, token=None, path="/mcp/user"):
    headers = dict(HEADERS)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    response = await client.post(path, json=body, headers=headers)
    if response.status_code != 200:
        return response, None
    data = next(line[5:] for line in response.text.splitlines() if line.startswith("data:"))
    return response, json.loads(data)


INIT = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "test", "version": "1"},
}
SHEET_TOOLS = {
    "search_user_source_sheets",
    "get_source_sheet",
    "create_source_sheet",
    "update_source_sheet",
    "save_skill",
    "save_finding",
}
# Served on /mcp/user only to a sign-in that granted the `assets` scope.
ASSET_TOOLS = {"save_asset"}


async def test_not_served_without_sign_in_configured(executor, monkeypatch):
    monkeypatch.delenv("MCP_OAUTH_SIGNING_KEY")
    async with http(executor) as client:
        response, _ = await rpc(client, "initialize", INIT)
    assert response.status_code == 404


async def test_unauthenticated_requests_get_the_oauth_challenge(executor):
    async with http(executor) as client:
        response, _ = await rpc(client, "initialize", INIT)
        metadata = await client.get(
            "/.well-known/oauth-protected-resource/mcp/user", headers={"Host": "chat.test"}
        )
    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    assert challenge.startswith("Bearer ")
    assert (
        f'resource_metadata="{ISSUER}/.well-known/oauth-protected-resource/mcp/user"' in challenge
    )
    # The challenge asks for the optional `assets` scope too: Claude requests exactly the
    # challenge's scope, so without it no token would carry `assets` and save_asset stays hidden.
    assert 'scope="sheets assets"' in challenge
    assert metadata.json()["resource"] == RESOURCE
    assert metadata.json()["authorization_servers"] == [ISSUER]
    # Only `sheets` is required of a token; `assets` is optional.
    assert metadata.json()["scopes_supported"] == ["sheets", "assets"]


@pytest.mark.parametrize(
    "token",
    [
        access_token(audience=f"{ISSUER}/mcp"),
        access_token(issuer="https://evil.test"),
        access_token(signing_key="another-key-" + "y" * 32),
        access_token(ttl_seconds=-60),
        access_token(scope="other"),
        "not-a-jwt",
    ],
)
async def test_bad_access_tokens_are_rejected(executor, token):
    async with http(executor) as client:
        response, _ = await rpc(client, "initialize", INIT, token=token)
    assert response.status_code in (401, 403)


async def test_sheet_tools_only_on_the_signed_in_endpoint(executor):
    async with http(executor) as client:
        _, user_tools = await rpc(client, "tools/list", {}, token=access_token())
        _, public_tools = await rpc(client, "tools/list", {}, path="/mcp")
    user_names = {t["name"] for t in user_tools["result"]["tools"]}
    public_names = {t["name"] for t in public_tools["result"]["tools"]}
    assert SHEET_TOOLS <= user_names
    assert not SHEET_TOOLS & public_names
    assert user_names == public_names | SHEET_TOOLS
    assert {t["name"] for t in tool_schemas.get_tools_for_surface("mcp_user")} == (
        SHEET_TOOLS | ASSET_TOOLS
    )
    assert not ASSET_TOOLS & {t["name"] for t in tool_schemas.get_tools_for_surface("agent")}


async def test_public_tools_still_work_when_signed_in(executor):
    async with http(executor) as client:
        _, result = await rpc(
            client,
            "tools/call",
            {"name": "get_text", "arguments": {"reference": "Genesis 1:1"}},
            token=access_token(),
        )
    assert "In the beginning" in result["result"]["content"][0]["text"]


async def test_sheet_tools_send_a_fresh_mcp_token_for_the_signed_in_user(executor, sefaria):
    async with http(executor) as client:
        _, result = await rpc(
            client,
            "tools/call",
            {"name": "search_user_source_sheets", "arguments": {}},
            token=access_token(user_id=42),
        )
    assert not result["result"].get("isError"), result
    [request] = sefaria
    assert request.url.path == "/api/sheets/user/42/date/0/0"
    sent = request.headers["X-Session-ID"]
    assert sefaria_tokens.user_id_from(sent, TOKEN_SECRET, aud=sefaria_tokens.API_AUDIENCE) == 42
    # Scoped to API use: it is not a login token, and the widget's secret cannot read it.
    assert (
        sefaria_tokens.user_id_from(sent, TOKEN_SECRET, aud=sefaria_tokens.LOGIN_AUDIENCE) is None
    )


async def test_signed_in_tools_never_send_the_sefaria_api_key(executor, sefaria, monkeypatch):
    monkeypatch.delenv("MCP_SEFARIA_API_KEY", raising=False)
    monkeypatch.setenv("SEFARIA_API_KEY", "sfr_test_fake_key")
    async with http(executor) as client:
        await rpc(
            client,
            "tools/call",
            {"name": "search_user_source_sheets", "arguments": {}},
            token=access_token(user_id=42),
        )
    assert sefaria
    for request in sefaria:
        assert "x-api-key" not in request.headers
        assert "sfr_test_fake_key" not in str(request.headers)


async def test_user_tool_sends_mcp_key(executor, sefaria, monkeypatch):
    monkeypatch.setenv("SEFARIA_API_KEY", "sfr_lakey456")
    monkeypatch.setenv("MCP_SEFARIA_API_KEY", "sfr_mcpkey123")
    async with http(executor) as client:
        await rpc(
            client,
            "tools/call",
            {"name": "search_user_source_sheets", "arguments": {}},
            token=access_token(user_id=42),
        )
    assert sefaria
    for request in sefaria:
        assert request.headers["x-api-key"] == "sfr_mcpkey123"
        assert "sfr_lakey456" not in str(request.headers)


async def test_concurrent_users_never_share_a_session(executor, sefaria):
    async with http(executor) as client:
        await asyncio.gather(
            *(
                rpc(
                    client,
                    "tools/call",
                    {"name": "search_user_source_sheets", "arguments": {}},
                    token=access_token(user_id=user_id),
                )
                for user_id in range(1, 9)
            )
        )
    for request in sefaria:
        path_user = int(request.url.path.split("/")[4])
        token_user = sefaria_tokens.user_id_from(
            request.headers["X-Session-ID"], TOKEN_SECRET, aud=sefaria_tokens.API_AUDIENCE
        )
        assert path_user == token_user
    assert len({r.url.path for r in sefaria}) == 8


ADMIN_TOOLS = {"list_topic_prompts", "update_topic_prompt"}


def admin_token(user_id: int = 42) -> str:
    return access_token(user_id=user_id, audience=ADMIN_RESOURCE, scope=access_tokens.ADMIN_SCOPE)


async def test_admin_endpoint_serves_only_the_topic_prompt_tools(executor):
    async with http(executor) as client:
        _, admin_tools = await rpc(client, "tools/list", {}, token=admin_token(), path="/mcp/admin")
        _, user_tools = await rpc(client, "tools/list", {}, token=access_token())
        metadata = await client.get(
            "/.well-known/oauth-protected-resource/mcp/admin", headers={"Host": "chat.test"}
        )
    tools = {t["name"]: t for t in admin_tools["result"]["tools"]}
    assert set(tools) == ADMIN_TOOLS
    assert tools["list_topic_prompts"]["annotations"]["readOnlyHint"] is True
    assert not ADMIN_TOOLS & {t["name"] for t in user_tools["result"]["tools"]}
    assert metadata.json()["resource"] == ADMIN_RESOURCE
    assert metadata.json()["scopes_supported"] == ["admin"]


async def test_tokens_only_work_on_their_own_endpoint(executor):
    async with http(executor) as client:
        user_at_admin, _ = await rpc(
            client, "initialize", INIT, token=access_token(), path="/mcp/admin"
        )
        admin_at_user, _ = await rpc(client, "initialize", INIT, token=admin_token())
    assert user_at_admin.status_code in (401, 403)
    assert admin_at_user.status_code in (401, 403)


async def test_admin_tools_call_sefaria_as_the_signed_in_user(executor, sefaria):
    async with http(executor) as client:
        _, listed = await rpc(
            client,
            "tools/call",
            {"name": "list_topic_prompts", "arguments": {"topic": ["shabbat"], "published": False}},
            token=admin_token(user_id=7),
            path="/mcp/admin",
        )
        _, updated = await rpc(
            client,
            "tools/call",
            {
                "name": "update_topic_prompt",
                "arguments": {"id": "p1", "lang": "en", "base_version": "v1", "prompt": "New"},
            },
            token=admin_token(user_id=7),
            path="/mcp/admin",
        )
    assert not listed["result"].get("isError") and not updated["result"].get("isError")
    get, patch = sefaria
    assert get.method == "GET" and get.url.path == "/api/admin/topic-prompts"
    assert get.url.params.get("topic") == "shabbat" and get.url.params.get("published") == "false"
    assert patch.method == "PATCH" and patch.url.path == "/api/admin/topic-prompts/p1"
    assert json.loads(patch.content) == {"lang": "en", "base_version": "v1", "prompt": "New"}
    for request in sefaria:
        sent = request.headers["X-Session-ID"]
        assert sefaria_tokens.user_id_from(sent, TOKEN_SECRET, aud=sefaria_tokens.API_AUDIENCE) == 7


async def test_a_version_conflict_shows_the_current_version(executor, sefaria):
    async with http(executor) as client:
        _, result = await rpc(
            client,
            "tools/call",
            {
                "name": "update_topic_prompt",
                "arguments": {"id": "stale", "lang": "en", "base_version": "v1", "prompt": "x"},
            },
            token=admin_token(),
            path="/mcp/admin",
        )
    assert result["result"]["isError"]
    error = json.loads(result["result"]["content"][0]["text"])["error"]
    assert "HTTP 409" in error and '"version": "v2"' in error


def test_admin_resource_defaults_beside_the_user_resource(monkeypatch):
    # The MCP host can differ from the issuer (as on the Coolify test app).
    monkeypatch.setenv("MCP_USER_RESOURCE_URL", "https://mcp.test/mcp/user")
    monkeypatch.delenv("MCP_ADMIN_RESOURCE_URL", raising=False)
    assert user_auth_settings()["admin_resource"] == "https://mcp.test/mcp/admin"


async def test_unknown_admin_tool_arguments_are_rejected_cleanly(executor, sefaria):
    async with http(executor) as client:
        _, result = await rpc(
            client,
            "tools/call",
            {"name": "list_topic_prompts", "arguments": {"q": "rest"}},
            token=admin_token(),
            path="/mcp/admin",
        )
    assert result["result"]["isError"]
    assert "Invalid arguments for list_topic_prompts" in result["result"]["content"][0]["text"]
    assert not sefaria


@pytest.mark.parametrize("path", ["/mcp/user/", "/mcp/admin/"])
async def test_signed_in_endpoints_serve_trailing_slash(executor, path):
    token = access_token() if path == "/mcp/user/" else admin_token()
    async with http(executor) as client:
        response, body = await rpc(client, "initialize", INIT, token=token, path=path)
        metadata = await client.get(
            f"/.well-known/oauth-protected-resource{path}", headers={"Host": "chat.test"}
        )
    assert response.status_code == 200
    assert "serverInfo" in body["result"]
    assert metadata.status_code == 200


# ---------------------------------------------------------------------------
# save_asset: the `assets` scope, and the Sefaria -> Social token trade end to end
# ---------------------------------------------------------------------------

SOCIAL = "https://social.test"
ASSET_HTML = (
    '<!doctype html><script type="application/json" id="sefaria-asset">'
    '{"v":1,"title":"Days","refs":[{"ref":"Genesis 1:1-5"}]}</script><p>hi</p>'
)


def assets_token(user_id: int = 42) -> str:
    return access_token(user_id=user_id, scope="sheets assets")


@pytest.fixture
def social(monkeypatch):
    """Sefaria's token route and Social's save route, behind one MockTransport."""
    monkeypatch.setenv("SOCIAL_API_BASE_URL", SOCIAL)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/api/social/token":
            return httpx.Response(200, json={"token": "social-identity-token", "expires_at": 1})
        if request.url.host == "social.test" and request.url.path == "/api/v1/claude-assets":
            if json.loads(request.content).get("dryRun"):
                return httpx.Response(200, json={"dryRun": True, "firstRef": "Genesis 1:1-5"})
            return httpx.Response(
                201,
                json={
                    "asset": {
                        "id": "a1",
                        "title": "Days",
                        "versions": [{"id": "v1", "n": 1, "contentUrl": "https://content.test/v1"}],
                    },
                    "version": {"id": "v1", "n": 1},
                    "created": True,
                    "unchanged": False,
                    "firstRef": "Genesis 1:1-5",
                },
            )
        return httpx.Response(404, json={})

    monkeypatch.setattr(
        sefaria_client_module.httpx,
        "AsyncClient",
        functools.partial(httpx.AsyncClient, transport=httpx.MockTransport(handler)),
    )
    return seen


async def test_save_asset_is_listed_only_with_the_assets_scope(executor):
    async with http(executor) as client:
        _, sheets_only = await rpc(client, "tools/list", {}, token=access_token())
        _, with_assets = await rpc(client, "tools/list", {}, token=assets_token())
        _, public = await rpc(client, "tools/list", {}, path="/mcp")
    assert not ASSET_TOOLS & {t["name"] for t in sheets_only["result"]["tools"]}
    assert {t["name"] for t in with_assets["result"]["tools"]} == (
        {t["name"] for t in sheets_only["result"]["tools"]} | ASSET_TOOLS
    )
    assert not ASSET_TOOLS & {t["name"] for t in public["result"]["tools"]}


async def test_save_asset_without_the_assets_scope_is_refused(executor, social):
    async with http(executor) as client:
        _, result = await rpc(
            client,
            "tools/call",
            {"name": "save_asset", "arguments": {"html": ASSET_HTML}},
            token=access_token(),
        )
    # Hidden by FastMCP's scope check: the tool does not exist for this sign-in.
    assert result["result"]["isError"]
    assert "Unknown tool" in result["result"]["content"][0]["text"]
    assert social == []  # nothing reached Sefaria or Social


async def test_save_asset_trades_the_mcp_token_and_saves_to_social(executor, social):
    async with http(executor) as client:
        _, result = await rpc(
            client,
            "tools/call",
            {"name": "save_asset", "arguments": {"html": ASSET_HTML}},
            token=assets_token(user_id=42),
        )
    assert not result["result"].get("isError"), result
    body = json.loads(result["result"]["content"][0]["text"])
    assert body["assetUrl"] == "https://content.test/v1"
    assert body["readerUrl"].endswith("/Genesis.1.1-5?a2=a1@v1&link=2-1")
    assert "verified" in body["message"]

    mint, dry, save = social
    assert mint.method == "POST" and mint.url.path == "/api/social/token"
    sent = mint.headers["X-Session-ID"]
    assert sefaria_tokens.user_id_from(sent, TOKEN_SECRET, aud=sefaria_tokens.API_AUDIENCE) == 42
    for request in (dry, save):
        assert request.headers["Authorization"] == "Bearer social-identity-token"
        assert "X-Session-ID" not in request.headers
    assert json.loads(dry.content) == {"html": ASSET_HTML, "dryRun": True}
    assert json.loads(save.content) == {"html": ASSET_HTML}
