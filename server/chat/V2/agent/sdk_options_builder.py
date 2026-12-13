"""Claude Agent SDK options builder with runtime feature detection."""

from __future__ import annotations

import inspect
import logging
import os
from typing import Any

_SDK_DEBUG_OFF_VALUES = frozenset({"0", "false", "no", "off"})


def _sdk_debug_enabled() -> bool:
    """Read CLAUDE_SDK_DEBUG. Unset keeps debug on; explicit falsy strings turn it off."""
    raw = os.environ.get("CLAUDE_SDK_DEBUG")
    if raw is None:
        return True
    return raw.strip().lower() not in _SDK_DEBUG_OFF_VALUES


class SDKOptionsBuilder:
    """Builds ClaudeAgentOptions compatible with multiple SDK versions."""

    def __init__(
        self,
        *,
        options_cls: type,
        model: str,
        max_tokens: int,
        temperature: float,
        braintrust_api_key: str,
        braintrust_project: str,
        mcp_server_name: str,
        braintrust_logging_enabled: bool = True,
        thinking_disabled: bool = True,
        logger: logging.Logger | None = None,
    ):
        self.options_cls = options_cls
        self.model = model
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.braintrust_api_key = braintrust_api_key
        self.braintrust_project = braintrust_project
        self.braintrust_logging_enabled = braintrust_logging_enabled
        self.mcp_server_name = mcp_server_name
        self.thinking_disabled = thinking_disabled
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

        if self._supports_option("max_tokens"):
            options_kwargs["max_tokens"] = self.max_tokens
        if self._supports_option("temperature"):
            options_kwargs["temperature"] = self.temperature
        if self._supports_option("include_partial_messages"):
            options_kwargs["include_partial_messages"] = True
        if self._supports_option("continue_conversation"):
            options_kwargs["continue_conversation"] = False
        if self._supports_option("env"):
            env: dict[str, str] = {
                "ANTHROPIC_API_KEY": os.environ.get("ANTHROPIC_API_KEY", ""),
            }
            if self.braintrust_logging_enabled:
                env["BRAINTRUST_API_KEY"] = self.braintrust_api_key
                env["BRAINTRUST_PROJECT"] = self.braintrust_project
            options_kwargs["env"] = env
        if debug_enabled:
            if self._supports_option("extra_args"):
                options_kwargs["extra_args"] = {"debug-to-stderr": None}
            if self._supports_option("stderr"):
                options_kwargs["stderr"] = lambda line: self.logger.warning("Claude CLI: %s", line)

        if self.thinking_disabled and self._supports_option("thinking"):
            options_kwargs["thinking"] = {"type": "disabled"}

        system_prompt_in_options = False
        if self._supports_option("system_prompt"):
            options_kwargs["system_prompt"] = system_prompt
            system_prompt_in_options = True

        return self.options_cls(**options_kwargs), system_prompt_in_options
