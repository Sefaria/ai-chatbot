"""Model profiles: defaults reproduce today's behaviour; 5.x profiles change every consumer."""

import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from django.test import override_settings

from chat.V2.agent.sdk_options_builder import SDKOptionsBuilder
from chatbot_server import model_defaults
from chatbot_server.model_profiles import (
    PROFILES,
    effort_for_model,
    get_profile,
    is_5x_model,
    resolve_settings,
    sampling_kwargs,
    thinking_for_model,
    tool_choice_kwargs,
)

HAIKU_4_5 = "claude-haiku-4-5-20251001"


def test_default_profile_reproduces_todays_ids_and_slugs():
    assert resolve_settings(None, {}) == {
        "AGENT_MODEL": "claude-sonnet-4-6",
        "APPETIZER_MODEL": "claude-haiku-5-5",
        "GUARDRAIL_MODEL": HAIKU_4_5,
        "ROUTER_MODEL": HAIKU_4_5,
        "SUMMARY_MODEL": HAIKU_4_5,
        "CORE_PROMPT_SLUG": "core-8fbc",
        "RESPONSE_FORMAT_PROMPT_SLUG": "response-format",
    }
    p = get_profile()
    assert (p.guardrail_max_tokens, p.router_max_tokens, p.rewriter_max_tokens) == (256, 256, 512)
    assert (p.appetizer_max_tokens, p.summary_max_tokens) == (1000, 500)
    assert p.thinking == "disabled" and p.effort is None


def test_model_defaults_follow_the_default_profile():
    assert model_defaults.AGENT_MODEL == "claude-sonnet-4-6"
    assert model_defaults.GUARDRAIL_MODEL == HAIKU_4_5
    assert model_defaults.ROUTER_MAX_TOKENS == 256


def test_sonnet_5_5_changes_every_consumer():
    resolved = resolve_settings("sonnet-5-5", {})
    assert resolved == {
        "AGENT_MODEL": "claude-sonnet-5-5",
        "APPETIZER_MODEL": "claude-haiku-5-5",
        "GUARDRAIL_MODEL": "claude-haiku-5-5",
        "ROUTER_MODEL": "claude-haiku-5-5",
        "SUMMARY_MODEL": "claude-haiku-5-5",
        "CORE_PROMPT_SLUG": "core-sonnet55-sandbox",
        "RESPONSE_FORMAT_PROMPT_SLUG": "response-format-sonnet55-sandbox",
    }
    p = get_profile("sonnet-5-5")
    for tokens in (
        p.appetizer_max_tokens,
        p.router_max_tokens,
        p.rewriter_max_tokens,
        p.guardrail_max_tokens,
        p.summary_max_tokens,
    ):
        assert tokens >= 1000
    assert p.thinking == "adaptive"


def test_env_overrides_win_over_the_profile():
    env = {"AGENT_MODEL": "m-agent", "CORE_PROMPT_SLUG": "core-x", "ROUTER_MODEL": "m-router"}
    resolved = resolve_settings("sonnet-5-5", env)
    assert resolved["AGENT_MODEL"] == "m-agent"
    assert resolved["CORE_PROMPT_SLUG"] == "core-x"
    assert resolved["ROUTER_MODEL"] == "m-router"
    assert resolved["GUARDRAIL_MODEL"] == "claude-haiku-5-5"


def test_unknown_profile_is_an_error_naming_the_known_ones():
    with pytest.raises(ValueError, match="sonnet-4-6"):
        get_profile("nope")


def _profile_settings(name):
    p = get_profile(name)
    return {
        "ACTIVE_MODEL_PROFILE": p,
        "GUARDRAIL_MODEL": p.guardrail_model,
        "APPETIZER_MODEL": p.appetizer_model,
    }


def test_api_flags_follow_the_model_id():
    assert sampling_kwargs("claude-sonnet-5-5", 0.0) == {}
    assert sampling_kwargs("claude-haiku-5-5", 0.0) == {}
    assert tool_choice_kwargs("claude-haiku-5-5", "t") == {"tool_choice": {"type": "auto"}}
    assert sampling_kwargs("claude-sonnet-4-6", 0.0) == {"temperature": 0.0}
    assert tool_choice_kwargs("claude-haiku-4-5-20251001", "t") == {
        "tool_choice": {"type": "tool", "name": "t"}
    }
    assert is_5x_model("claude-opus-5-1") and not is_5x_model("claude-opus-4-1")
    assert not is_5x_model(None) and not is_5x_model("custom-model")


def test_thinking_and_effort_follow_the_model_id():
    old, new = get_profile("sonnet-4-6"), get_profile("sonnet-5-5")
    # 5.x model under the default profile: never "disabled".
    assert thinking_for_model("claude-sonnet-5-5", old) == "adaptive"
    assert effort_for_model("claude-sonnet-5-5", old) is None
    # Load-test haiku 4.5 under the 5.5 profile: no adaptive thinking, no effort.
    assert thinking_for_model("claude-haiku-4-5-20251001", new) == "disabled"
    assert effort_for_model("claude-haiku-4-5-20251001", new) is None
    assert thinking_for_model("claude-sonnet-5-5", new) == "adaptive"
    assert effort_for_model("claude-sonnet-5-5", new) == "high"
    assert thinking_for_model("claude-sonnet-4-6", old) == "disabled"


def test_guardrail_model_env_override_under_default_profile_sends_no_temperature():
    from chat.V2.guardrail.guardrail_service import GuardrailService

    svc = GuardrailService.__new__(GuardrailService)
    svc.client = MagicMock()
    svc._load_prompt = MagicMock(return_value="p")
    svc._parse_response = MagicMock(return_value="ok")
    with (
        override_settings(
            ACTIVE_MODEL_PROFILE=get_profile("sonnet-4-6"), GUARDRAIL_MODEL="claude-haiku-5-5"
        ),
        patch("chat.V2.guardrail.guardrail_service.tracked_messages_create") as create,
    ):
        svc.check_message("hello")
    assert "temperature" not in create.call_args.kwargs


def test_appetizer_model_env_override_wins_over_the_profile():
    import asyncio

    from chat.V2.appetizer.appetizer_service import AppetizerService

    svc = AppetizerService.__new__(AppetizerService)
    svc.client = MagicMock()
    with (
        override_settings(
            ACTIVE_MODEL_PROFILE=get_profile("sonnet-4-6"), APPETIZER_MODEL="claude-haiku-4-5"
        ),
        patch("chat.V2.appetizer.appetizer_service.tracked_messages_create") as create,
    ):
        create.return_value = SimpleNamespace(content=[SimpleNamespace(type="text", text="{}")])
        asyncio.run(svc._extract_candidates_via_llm("hi", ""))
    assert create.call_args.kwargs["model"] == "claude-haiku-4-5"


def _agent_builder_kwargs(profile_name, **service_kwargs):
    from chat.V2.agent import claude_service

    captured = {}

    class Builder:
        def __init__(self, **kw):
            captured.update(kw)
            raise RuntimeError("stop")

    with (
        override_settings(
            ACTIVE_MODEL_PROFILE=get_profile(profile_name), **service_kwargs.pop("settings", {})
        ),
        patch.object(claude_service, "SDKOptionsBuilder", Builder),
        patch.object(claude_service, "SefariaClient"),
        patch.object(claude_service, "SefariaToolExecutor"),
        patch.object(claude_service, "get_anthropic_client"),
        patch.object(claude_service, "get_braintrust_config"),
        patch.object(claude_service.ClaudeAgentService, "_setup_braintrust_tracing"),
        pytest.raises(RuntimeError, match="stop"),
    ):
        claude_service.ClaudeAgentService(prompt_service=MagicMock(), **service_kwargs)
    return captured


def test_agent_model_env_override_under_default_profile_sends_no_disabled_thinking():
    got = _agent_builder_kwargs("sonnet-4-6", settings={"AGENT_MODEL": "claude-sonnet-5-5"})
    assert got["model"] == "claude-sonnet-5-5"
    assert got["thinking"] == "adaptive" and got["effort"] is None


def test_loadtest_model_gets_only_what_its_id_supports():
    got = _agent_builder_kwargs("sonnet-5-5", is_load_test=True)
    assert got["model"] == "claude-haiku-4-5-20251001"
    assert got["thinking"] == "disabled" and got["effort"] is None


def test_model_defaults_runs_as_a_script_like_push_prompts_yml():
    import subprocess
    import sys
    from pathlib import Path

    script = Path(model_defaults.__file__)
    # The CI step runs `python server/chatbot_server/model_defaults.py` from the repo root with no Django.
    result = subprocess.run(
        [sys.executable, str(script)],
        cwd=script.parents[2],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("name,expects_temp", [("sonnet-4-6", True), ("sonnet-5-5", False)])
def test_guardrail_request_follows_profile(name, expects_temp):
    from chat.V2.guardrail.guardrail_service import GuardrailService

    svc = GuardrailService.__new__(GuardrailService)
    svc.client = MagicMock()
    svc._load_prompt = MagicMock(return_value="p")
    svc._parse_response = MagicMock(return_value="ok")
    with (
        override_settings(**_profile_settings(name)),
        patch("chat.V2.guardrail.guardrail_service.tracked_messages_create") as create,
    ):
        svc.check_message("hello")
    kwargs = create.call_args.kwargs
    assert ("temperature" in kwargs) is expects_temp
    assert kwargs["max_tokens"] == get_profile(name).guardrail_max_tokens


@pytest.mark.parametrize("name", ["sonnet-4-6", "sonnet-5-5"])
def test_appetizer_request_follows_profile(name):
    import asyncio
    import json

    from chat.V2.appetizer.appetizer_service import AppetizerService

    svc = AppetizerService.__new__(AppetizerService)
    svc.client = MagicMock()
    with (
        override_settings(**_profile_settings(name)),
        patch("chat.V2.appetizer.appetizer_service.tracked_messages_create") as create,
    ):
        create.return_value = SimpleNamespace(
            content=[
                SimpleNamespace(
                    type="text", text=json.dumps({"candidates": [{"label": "Shabbat"}]})
                )
            ]
        )
        result = asyncio.run(svc._extract_candidates_via_llm("hi", ""))
    kwargs = create.call_args.kwargs
    profile = get_profile(name)
    assert kwargs["model"] == profile.appetizer_model
    assert kwargs["max_tokens"] == profile.appetizer_max_tokens
    assert "output_config" in kwargs
    assert "tools" not in kwargs and "tool_choice" not in kwargs and "temperature" not in kwargs
    assert result and result[0].label == "Shabbat"


class _Options:
    def __init__(self, model, thinking=None, effort=None, **kw):
        self.thinking, self.effort = thinking, effort


def _build(**kw):
    builder = SDKOptionsBuilder(
        options_cls=_Options,
        model="m",
        max_tokens=1,
        braintrust_api_key="k",
        braintrust_project="p",
        mcp_server_name="s",
        **kw,
    )
    return builder.build(system_prompt="s", mcp_server=object(), allowed_tools=[])[0]


def test_builder_default_thinking_disabled_and_no_effort():
    o = _build()
    assert o.thinking == {"type": "disabled"} and o.effort is None


def test_builder_passes_profile_thinking_and_effort():
    p = get_profile("sonnet-5-5")
    o = _build(thinking=p.thinking, effort=p.effort)
    assert o.thinking == {"type": "adaptive"} and o.effort == "high"


def test_builder_sends_nothing_when_sdk_lacks_options():
    class Bare:
        def __init__(self, model, permission_mode, mcp_servers, allowed_tools):
            self.kwargs = (model, permission_mode, mcp_servers, allowed_tools)

    builder = SDKOptionsBuilder(
        options_cls=Bare,
        model="m",
        max_tokens=1,
        braintrust_api_key="k",
        braintrust_project="p",
        mcp_server_name="s",
        thinking="adaptive",
        effort="high",
    )
    builder.build(system_prompt="s", mcp_server=object(), allowed_tools=[])


def test_every_profile_has_distinct_name_key():
    assert all(k == p.name for k, p in PROFILES.items())


def test_appetizer_warns_when_reply_has_no_text_block():
    import asyncio

    from chat.V2.appetizer.appetizer_service import AppetizerService

    svc = AppetizerService.__new__(AppetizerService)
    svc.client = MagicMock()
    with (
        override_settings(**_profile_settings("sonnet-5-5")),
        patch("chat.V2.appetizer.appetizer_service.tracked_messages_create") as create,
        patch("chat.V2.appetizer.appetizer_service.logger") as log,
    ):
        create.return_value = SimpleNamespace(content=[SimpleNamespace(type="thinking")])
        result = asyncio.run(svc._extract_candidates_via_llm("hi", ""))
    assert result == []
    assert "no text block" in log.warning.call_args.args[0]


def test_settings_prompt_slugs_come_from_the_active_profile():
    from django.conf import settings

    expected = resolve_settings(settings.ANSWER_MODEL_PROFILE, os.environ)
    assert settings.CORE_PROMPT_SLUG == expected["CORE_PROMPT_SLUG"]
    assert settings.RESPONSE_FORMAT_PROMPT_SLUG == expected["RESPONSE_FORMAT_PROMPT_SLUG"]


def test_sonnet_5_5_prompt_files_keep_grounding_rule_and_placeholder():
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    p = get_profile("sonnet-5-5")
    core = (root / p.core_prompt_file).read_text(encoding="utf8")
    fmt = (root / p.response_format_prompt_file).read_text(encoding="utf8")
    assert p.core_prompt_file.endswith("core_sonnet55.md")
    assert p.response_format_prompt_file.endswith("response_format_sonnet55.md")
    assert "{{{response_format}}}" in core
    assert "{{response_format}}" not in core.replace("{{{response_format}}}", "")
    assert "comes from a Sefaria tool result" in core
    assert "<response_format>" in fmt
    # Narration is limited, not banned: one short sentence before a tool call is allowed.
    assert "you may write one short" in core
    for banned in ("Do not narrate", "Never narrate between", "no narration"):
        assert banned.lower() not in core.lower()
