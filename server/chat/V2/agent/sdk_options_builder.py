"""Claude Agent SDK options builder with runtime feature detection."""

from __future__ import annotations

import atexit
import inspect
import logging
import os
import shutil
import tempfile
from typing import Any

_MAX_MCP_OUTPUT_TOKENS = 60_000

_SDK_DEBUG_ON_VALUES = frozenset({"1", "true", "yes", "on"})

# The CLI subprocess inherits the server's environment; names that look secret are blanked
# unless the CLI needs them.
_SECRET_NAME_PARTS = (
    "KEY",
    "SECRET",
    "TOKEN",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "DATABASE_URL",
    "DSN",
)
_CLI_SECRET_ALLOWLIST = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "BRAINTRUST_API_KEY",
    }
)

_ISOLATION_ENV = {
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    # Load the Sefaria tools up front instead of spending a model call on ToolSearch.
    "ENABLE_TOOL_SEARCH": "false",
}

_empty_cwd: str | None = None


def _empty_cli_cwd() -> str:
    """One empty temporary directory per process, so the CLI finds no project files."""
    global _empty_cwd
    if _empty_cwd is None or not os.path.isdir(_empty_cwd):
        _empty_cwd = tempfile.mkdtemp(prefix="agent-cwd-")
        atexit.register(shutil.rmtree, _empty_cwd, ignore_errors=True)
    return _empty_cwd


def _blanked_secrets() -> dict[str, str]:
    """Empty values for every inherited secret-looking variable the CLI does not need."""
    return {
        name: ""
        for name in os.environ
        if name not in _CLI_SECRET_ALLOWLIST
        and any(part in name.upper() for part in _SECRET_NAME_PARTS)
    }


def _sdk_debug_enabled() -> bool:
    """Read CLAUDE_SDK_DEBUG. Unset means off; only explicit truthy strings turn it on."""
    raw = os.environ.get("CLAUDE_SDK_DEBUG")
    if raw is None:
        return False
    return raw.strip().lower() in _SDK_DEBUG_ON_VALUES


class SDKOptionsBuilder:
    """Builds ClaudeAgentOptions compatible with multiple SDK versions."""

    def __init__(
        self,
        *,
        options_cls: type,
        model: str,
        max_tokens: int,
        temperature: float | None = None,
        max_turns: int | None = None,
        max_budget_usd: float | None = None,
        braintrust_api_key: str,
        braintrust_project: str,
        mcp_server_name: str,
        braintrust_logging_enabled: bool = True,
        thinking_disabled: bool = True,
        thinking: str | None = None,
        effort: str | None = None,
        logger: logging.Logger | None = None,
    ):
        self.options_cls = options_cls
        self.model = model
        self.max_tokens = max_tokens
        # Kept for callers; the Agent SDK has no temperature option, so it is not sent.
        self.temperature = temperature
        self.max_turns = max_turns
        self.max_budget_usd = max_budget_usd
        self.braintrust_api_key = braintrust_api_key
        self.braintrust_project = braintrust_project
        self.braintrust_logging_enabled = braintrust_logging_enabled
        self.mcp_server_name = mcp_server_name
        self.thinking_disabled = thinking_disabled
        # Model-profile values: thinking is "disabled", "adaptive" or None (fall back to
        # thinking_disabled); effort is "low".."max" or None (model default).
        self.thinking = thinking
        self.effort = effort
        self.logger = logger or logging.getLogger("chat.agent")

    def _supports_option(self, option_name: str) -> bool:
        """Check whether the installed SDK constructor accepts an option."""
        try:
            signature = inspect.signature(self.options_cls)
        except (TypeError, ValueError):
            return False

        for param in signature.parameters.values():
            if param.kind == inspect.Parameter.VAR_KEYWORD:
                return True

        return option_name in signature.parameters

    def build(
        self,
        *,
        system_prompt: str,
        mcp_server: Any,
        allowed_tools: list[str],
    ) -> tuple[Any, bool]:
        """Construct options and return (options, system_prompt_in_options)."""
        options_kwargs: dict[str, Any] = {
            "model": self.model,
            "permission_mode": "dontAsk",
            "mcp_servers": {self.mcp_server_name: mcp_server},
            "allowed_tools": allowed_tools,
        }

        # Only the MCP server passed above: no config files, no user/project settings.
        if self._supports_option("strict_mcp_config"):
            options_kwargs["strict_mcp_config"] = True
        if self._supports_option("setting_sources"):
            options_kwargs["setting_sources"] = []

        # Limit the agent to its MCP tools: `tools=[]` sets the CLI's own tool list
        # to empty (allowed_tools only controls approval).
        if self._supports_option("tools"):
            options_kwargs["tools"] = []

        debug_enabled = _sdk_debug_enabled()

        # ClaudeAgentOptions has no max_tokens or temperature: they never reached the API.
        # The output cap goes to the CLI through its environment (set below).
        if self.max_turns is not None and self._supports_option("max_turns"):
            options_kwargs["max_turns"] = self.max_turns
        if self.max_budget_usd is not None and self._supports_option("max_budget_usd"):
            options_kwargs["max_budget_usd"] = self.max_budget_usd
        if self._supports_option("include_partial_messages"):
            options_kwargs["include_partial_messages"] = True
        if self._supports_option("continue_conversation"):
            options_kwargs["continue_conversation"] = False
        if self._supports_option("env"):
            env: dict[str, str] = {
                **_blanked_secrets(),
                **_ISOLATION_ENV,
                "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(self.max_tokens),
                # Tool results are capped near 20,000 characters (tool_executor), up to ~2.5 tokens each; keep the CLI
                # limit above that so a result is never saved to a file the model cannot read.
                "MAX_MCP_OUTPUT_TOKENS": str(_MAX_MCP_OUTPUT_TOKENS),
                "ANTHROPIC_API_KEY": os.environ.get("ANTHROPIC_API_KEY", ""),
            }
            if self.braintrust_logging_enabled:
                env["BRAINTRUST_API_KEY"] = self.braintrust_api_key
                env["BRAINTRUST_PROJECT"] = self.braintrust_project
            options_kwargs["env"] = env
        if self._supports_option("cwd"):
            options_kwargs["cwd"] = _empty_cli_cwd()
        if debug_enabled:
            if self._supports_option("extra_args"):
                options_kwargs["extra_args"] = {"debug-to-stderr": None}
            if self._supports_option("stderr"):
                options_kwargs["stderr"] = lambda line: self.logger.warning("Claude CLI: %s", line)

        # An SDK without these options gets nothing, never an error.
        thinking_type = self.thinking or ("disabled" if self.thinking_disabled else None)
        if thinking_type and self._supports_option("thinking"):
            options_kwargs["thinking"] = {"type": thinking_type}
        if self.effort and self._supports_option("effort"):
            options_kwargs["effort"] = self.effort

        system_prompt_in_options = False
        if self._supports_option("system_prompt"):
            options_kwargs["system_prompt"] = system_prompt
            system_prompt_in_options = True

        return self.options_cls(**options_kwargs), system_prompt_in_options
