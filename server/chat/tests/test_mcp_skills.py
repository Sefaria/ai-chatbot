"""Skills served over MCP (the io.modelcontextprotocol/skills extension) on the public surface."""

import re
from unittest.mock import MagicMock

import httpx
import pytest
from fastmcp import Client
from fastmcp.skills import SkillsClientExtension
from prometheus_client import REGISTRY

from chat.V2.agent.tool_executor import SefariaToolExecutor
from chat.V2.agent.tool_schemas import get_tools_for_surface
from mcp_server.app import SKILLS_DIR, build_app, build_server, skill_name

SKILLS = {"find-a-source", "compare-commentaries", "cite-correctly"}
NO_REQUEST = {"client": "unknown", "surface": "unknown"}


@pytest.fixture
def server():
    return build_server(SefariaToolExecutor(client=MagicMock()))


def _sample(name, **labels):
    return REGISTRY.get_sample_value(name, {"server": "chatbot-mcp", **labels}) or 0.0


async def test_public_server_lists_the_reviewed_skills(server):
    async with Client(server, extensions=[SkillsClientExtension()]) as client:
        skills = await client.list_skills()
    assert {s.frontmatter.name for s in skills} == SKILLS


async def test_skill_reads_back_verified(server):
    async with Client(server, extensions=[SkillsClientExtension()]) as client:
        skill = await client.read_skill("skill://cite-correctly/SKILL.md")
    assert skill.name == "cite-correctly"
    assert b"validate_refs" in skill.files["SKILL.md"]


def test_skills_only_name_tools_the_public_server_has():
    tools = {s["name"] for s in get_tools_for_surface("mcp")}
    for path in SKILLS_DIR.rglob("SKILL.md"):
        named = set(re.findall(r"`([a-z_]+)`", path.read_text()))
        assert named - {"cite-correctly"} <= tools, path


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        ("skill://find-a-source/SKILL.md", "find-a-source"),
        ("skill://made-up/SKILL.md", "other"),
        ("skill://find-a-source/references/x.md", None),
        ("https://example.com/SKILL.md", None),
    ],
)
def test_skill_label_is_bounded(uri, expected):
    assert skill_name(uri, frozenset(SKILLS)) == expected


async def test_skill_listing_and_loads_are_counted(server):
    listed = _sample("mcp_skill_requests_total", method="skills/list", **NO_REQUEST)
    loaded = _sample("mcp_skill_loads_total", skill="find-a-source", **NO_REQUEST)
    async with Client(server, extensions=[SkillsClientExtension()]) as client:
        await client.list_skills()
        await client.read_resource("skill://find-a-source/SKILL.md")
    assert _sample("mcp_skill_requests_total", method="skills/list", **NO_REQUEST) == listed + 1
    assert _sample("mcp_skill_loads_total", skill="find-a-source", **NO_REQUEST) == loaded + 1


META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {
        "extensions": {"io.modelcontextprotocol/skills": {}}
    },
}


async def _post(method):
    """One JSON-RPC request to /mcp over the real stateless HTTP app, as a 2026-07-28 client sends it."""
    app = build_app(SefariaToolExecutor(client=MagicMock()))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            r = await client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": {"_meta": META}},
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": "2026-07-28",
                    "Mcp-Method": method,
                },
            )
    assert r.status_code == 200, r.text
    return r.json()["result"]


async def test_http_discover_advertises_skills():
    # Claude Code asks for skills only after server/discover advertises the extension.
    result = await _post("server/discover")
    assert "io.modelcontextprotocol/skills" in result["capabilities"]["extensions"]


async def test_http_skills_list_serves_the_reviewed_skills():
    result = await _post("skills/list")
    assert {s["frontmatter"]["name"] for s in result["skills"]} == SKILLS


async def test_a_metrics_failure_never_breaks_skill_requests(server, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("registry down")

    monkeypatch.setattr("mcp_server.app.metrics.labels", broken)
    async with Client(server, extensions=[SkillsClientExtension()]) as client:
        skills = await client.list_skills()
        contents = await client.read_resource("skill://find-a-source/SKILL.md")
    assert {s.frontmatter.name for s in skills} == SKILLS
    assert "semantic_search" in contents[0].text


@pytest.mark.parametrize("surface", ["user", "admin"])
async def test_private_surfaces_serve_no_skills(monkeypatch, surface):
    monkeypatch.setenv("MCP_TOKEN_SECRET", "test-mcp-token-secret")
    monkeypatch.setenv("MCP_OAUTH_SIGNING_KEY", "test-signing-key-" + "x" * 32)
    monkeypatch.setenv("MCP_OAUTH_ISSUER", "https://chat.test")
    from mcp_server import app as app_module

    settings = app_module.user_auth_settings()
    executor = SefariaToolExecutor(client=MagicMock())
    mcp = (
        app_module.build_user_server(executor, settings)
        if surface == "user"
        else app_module.build_admin_server(settings)
    )
    async with Client(mcp, extensions=[SkillsClientExtension()]) as client:
        resources = await client.list_resources()
        with pytest.raises(Exception, match="does not advertise the Skills extension"):
            await client.list_skills()
    assert not [r for r in resources if str(r.uri).startswith("skill://")]
