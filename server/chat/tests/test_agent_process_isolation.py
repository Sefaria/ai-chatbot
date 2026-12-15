"""The agent CLI subprocess runs isolated: no project files, no memory, no stray secrets."""

import os
import re

from chat.V2.agent.sdk_options_builder import SDKOptionsBuilder

PLANTED = {
    "DJANGO_SECRET_KEY": "planted-django-secret",
    "DB_PASSWORD": "planted-db-password",
    "CHATBOT_USER_TOKEN_SECRET": "planted-token-secret",
    "MCP_OAUTH_SIGNING_KEY": "planted-signing-key",
    "SEFARIA_API_KEY": "planted-sefaria-key",
    "SENTRY_DSN": "https://planted@sentry.example/1",
}
SECRET_NAME = re.compile(r"KEY|SECRET|TOKEN|PASSWORD|DSN", re.I)


def _options(monkeypatch):
    for name, value in PLANTED.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "planted-anthropic")
    builder = SDKOptionsBuilder(
        options_cls=lambda **kwargs: kwargs,
        model="claude-test",
        max_tokens=1000,
        temperature=0.0,
        braintrust_api_key="bt",
        braintrust_project="p",
        braintrust_logging_enabled=False,
        mcp_server_name="sefaria",
    )
    options, _ = builder.build(system_prompt="s", mcp_server=object(), allowed_tools=[])
    return options


def test_cli_env_carries_no_planted_secret(monkeypatch):
    env = _options(monkeypatch)["env"]
    for name, value in env.items():
        if SECRET_NAME.search(name) and name not in {
            "ANTHROPIC_API_KEY",
            "CLAUDE_CODE_MAX_OUTPUT_TOKENS",
            "MAX_MCP_OUTPUT_TOKENS",
        }:
            assert value == "", f"{name} reaches the CLI with a value"
    assert not set(PLANTED.values()) & set(env.values())
    assert env["ANTHROPIC_API_KEY"] == "planted-anthropic"


def test_every_planted_secret_is_blanked(monkeypatch):
    env = _options(monkeypatch)["env"]
    assert all(env[name] == "" for name in PLANTED)


def test_cli_auth_tokens_are_not_blanked(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "planted-auth-token")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "planted-oauth-token")
    env = _options(monkeypatch)["env"]
    # Left out of the blanked set, so the CLI inherits the real values.
    assert "ANTHROPIC_AUTH_TOKEN" not in env
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env


def test_cli_reads_no_claude_md_or_memory_and_sends_no_extra_traffic(monkeypatch):
    env = _options(monkeypatch)["env"]
    assert env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1"
    assert env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    assert env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"


def test_cli_loads_the_sefaria_tools_up_front_without_a_tool_search_round_trip(monkeypatch):
    env = _options(monkeypatch)["env"]
    assert env["ENABLE_TOOL_SEARCH"] == "false"


def test_cli_runs_in_an_empty_directory(monkeypatch):
    cwd = _options(monkeypatch)["cwd"]
    assert os.path.isdir(cwd)
    assert os.listdir(cwd) == []


def _sdk_requirement_line():
    from pathlib import Path

    lines = (Path(__file__).resolve().parents[2] / "requirements.txt").read_text().splitlines()
    index = next(i for i, line in enumerate(lines) if line.startswith("claude-agent-sdk"))
    return lines[index], lines[:index]


def test_sdk_floor_is_installed_and_explained():
    import importlib.metadata
    import re

    line, before = _sdk_requirement_line()
    floor = re.search(r">=([\d.]+)", line).group(1)
    as_tuple = lambda v: tuple(int(p) for p in v.split("."))  # noqa: E731
    # The floor must be a version that is installed (and so tested), not one nobody ran.
    assert as_tuple(floor) <= as_tuple(importlib.metadata.version("claude-agent-sdk"))
    assert "<0.3" in line
    # The lines above the requirement say why the floor is what it is.
    comment = " ".join(before[-6:])
    assert "floor" in comment and floor in comment
