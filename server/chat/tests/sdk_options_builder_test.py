"""Tests for the CLAUDE_SDK_DEBUG switch in SDKOptionsBuilder.

Covers:
- unset variable keeps debug output off
- explicit falsy strings keep debug output off
- explicit truthy strings turn debug output on
"""

import pytest

from chat.V2.agent.sdk_options_builder import SDKOptionsBuilder


def _capturing_options_cls(**kwargs):
    """Stand-in for ClaudeAgentOptions that records the kwargs it receives."""
    return kwargs


def _build_options(monkeypatch, debug_value):
    if debug_value is None:
        monkeypatch.delenv("CLAUDE_SDK_DEBUG", raising=False)
    else:
        monkeypatch.setenv("CLAUDE_SDK_DEBUG", debug_value)

    builder = SDKOptionsBuilder(
        options_cls=_capturing_options_cls,
        model="claude-test",
        max_tokens=1000,
        temperature=0.5,
        braintrust_api_key="bt-key",
        braintrust_project="bt-project",
        mcp_server_name="sefaria",
    )
    options, _ = builder.build(system_prompt="test", mcp_server=object(), allowed_tools=[])
    return options


class TestSDKDebugSwitch:
    def test_unset_keeps_debug_disabled(self, monkeypatch):
        options = _build_options(monkeypatch, None)
        assert "extra_args" not in options
        assert "stderr" not in options

    @pytest.mark.parametrize("value", ["0", "false", "FALSE", " 0 ", "no", "off"])
    def test_falsy_values_disable_debug(self, monkeypatch, value):
        options = _build_options(monkeypatch, value)
        assert "extra_args" not in options
        assert "stderr" not in options

    @pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on"])
    def test_truthy_values_enable_debug(self, monkeypatch, value):
        options = _build_options(monkeypatch, value)
        assert options.get("extra_args") == {"debug-to-stderr": None}
        assert "stderr" in options


class TestLargeResultGuard:
    def test_cli_token_limit_is_set_explicitly(self, monkeypatch):
        options = _build_options(monkeypatch, None)
        assert options["env"]["MAX_MCP_OUTPUT_TOKENS"] == "60000"

    def test_capped_result_stays_below_cli_token_limit(self, monkeypatch):
        """A capped tool result must never reach the CLI limit that saves results to a file."""
        from chat.V2.agent.tool_executor import MAX_TOOL_RESULT_CHARS, _truncate_result

        limit = int(_build_options(monkeypatch, None)["env"]["MAX_MCP_OUTPUT_TOKENS"])
        worst_case = _truncate_result("א" * (MAX_TOOL_RESULT_CHARS * 3), "get_text", {})
        # Conservative Hebrew-plus-JSON bound: 2.5 tokens per character, marker included.
        assert len(worst_case) * 2.5 < limit
