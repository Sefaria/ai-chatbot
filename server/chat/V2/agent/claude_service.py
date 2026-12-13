"""
Claude Agent Service — public facade for the V2 Sefaria chatbot runtime.

The implementation is split into focused modules under chat/V2/agent:
- turn orchestration
- guardrail gate
- SDK option compatibility
- SDK execution loop
- tool runtime bridge
- trace logging and metrics mapping
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable

import braintrust
from braintrust.wrappers.claude_agent_sdk import setup_claude_agent_sdk
from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, create_sdk_mcp_server, tool
from claude_agent_sdk.types import AssistantMessage, ResultMessage

from chatbot_server.model_profiles import effort_for_model, thinking_for_model

from ..prompts import PromptService, get_prompt_service
from ..utils import get_anthropic_client, get_braintrust_config
from .contracts import (
    AgentProgressUpdate,
    AgentResponse,
    CancelCheck,
    ConversationMessage,
    MessageContext,
    TurnCancelled,
)
from .guardrail_gate import DefaultGuardrailGate
from .router import Router
from .sdk_options_builder import SDKOptionsBuilder
from .sdk_runner import ClaudeSDKRunner
from .sefaria_client import SefariaClient
from .tool_executor import SefariaToolExecutor
from .tool_runtime import ToolRuntime
from .tool_surface import MCP_SERVER_NAME
from .trace_logger import BraintrustTraceLogger
from .tracing_guard import conversation_session, install_tracing_guard
from .turn_orchestrator import TurnOrchestrator

logger = logging.getLogger("chat.agent")

# Track whether setup_claude_agent_sdk has been called for this process.
_BRAINTRUST_SETUP_DONE = False


class ClaudeAgentService:
    """Public service entrypoint for running one Claude agent turn."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        max_iterations: int = 10,
        max_tokens: int | None = None,
        prompt_service: PromptService | None = None,
        is_load_test: bool = False,
    ):
        if (
            ClaudeAgentOptions is None
            or ClaudeSDKClient is None
            or create_sdk_mcp_server is None
            or tool is None
        ):
            raise RuntimeError(
                "claude-agent-sdk is required. Install with `pip install claude-agent-sdk`."
            )

        self.client = get_anthropic_client(api_key)
        self.prompt_service = prompt_service or get_prompt_service()
        bt = get_braintrust_config()
        self.braintrust_api_key = bt.api_key
        self.braintrust_project = bt.project

        from django.conf import settings as django_settings

        self.braintrust_logging_enabled = (
            django_settings.BRAINTRUST_LOGGING_ENABLED and not is_load_test
        )

        api_key_str = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        if not os.environ.get("ANTHROPIC_API_KEY"):
            os.environ["ANTHROPIC_API_KEY"] = api_key_str

        self.model = model or (
            django_settings.LOAD_TEST_MODEL if is_load_test else django_settings.AGENT_MODEL
        )
        self.max_iterations = max_iterations
        self.max_tokens = max_tokens or django_settings.AGENT_MAX_OUTPUT_TOKENS

        self.sefaria_client = SefariaClient()
        self.tool_executor = SefariaToolExecutor(self.sefaria_client, bound_results=True)
        self._mcp_server_name = MCP_SERVER_NAME

        self._setup_braintrust_tracing()

        tool_runtime = ToolRuntime(tool_executor=self.tool_executor, decorator_fn=tool)
        profile = django_settings.ACTIVE_MODEL_PROFILE
        options_builder = SDKOptionsBuilder(
            options_cls=ClaudeAgentOptions,
            model=self.model,
            max_tokens=self.max_tokens,
            max_turns=django_settings.AGENT_MAX_TURNS,
            max_budget_usd=django_settings.AGENT_MAX_BUDGET_USD,
            thinking=thinking_for_model(self.model, profile),
            effort=effort_for_model(self.model, profile),
            braintrust_api_key=self.braintrust_api_key,
            braintrust_project=self.braintrust_project,
            braintrust_logging_enabled=self.braintrust_logging_enabled,
            mcp_server_name=self._mcp_server_name,
            logger=logger,
        )
        sdk_runner = ClaudeSDKRunner(
            client_cls=ClaudeSDKClient,
            assistant_message_cls=AssistantMessage,
            result_message_cls=ResultMessage,
            timeout_s=django_settings.AGENT_TURN_TIMEOUT_S,
            duplicate_tool_call_limit=django_settings.AGENT_DUPLICATE_TOOL_CALL_LIMIT,
            mcp_server_name=self._mcp_server_name,
            tool_surface_enforce=django_settings.AGENT_TOOL_SURFACE_ENFORCE,
        )
        guardrail_gate = DefaultGuardrailGate(logger=logger)
        trace_logger = BraintrustTraceLogger()
        self._orchestrator = TurnOrchestrator(
            model=self.model,
            mcp_server_name=self._mcp_server_name,
            prompt_service=self.prompt_service,
            create_mcp_server=create_sdk_mcp_server,
            tool_runtime=tool_runtime,
            options_builder=options_builder,
            sdk_runner=sdk_runner,
            guardrail_gate=guardrail_gate,
            router=Router(logger=logger),
            trace_logger=trace_logger,
            logging_enabled=self.braintrust_logging_enabled,
        )

    def _setup_braintrust_tracing(self) -> None:
        """Ensure Braintrust tracing is initialized for this process.

        Calls setup_claude_agent_sdk once to enable automatic SDK span tracing,
        and installs the tracing guard so load-test threads can suppress spans.
        """
        if not self.braintrust_logging_enabled:
            return
        global _BRAINTRUST_SETUP_DONE
        if not _BRAINTRUST_SETUP_DONE:
            setup_claude_agent_sdk(project=self.braintrust_project, api_key=self.braintrust_api_key)
            install_tracing_guard()
            _BRAINTRUST_SETUP_DONE = True

    async def send_message(
        self,
        messages: list[ConversationMessage],
        core_prompt_id: str | None = None,
        on_progress: Callable[[AgentProgressUpdate], None] | None = None,
        context: MessageContext | None = None,
        should_cancel: CancelCheck | None = None,
    ) -> AgentResponse:
        """Run one chat turn and return the final response payload.

        `should_cancel` is polled between steps; when it returns True the turn
        raises TurnCancelled and the agent subprocess is torn down.
        """
        context = context or MessageContext()

        cancelled_turn: TurnCancelled | None = None

        async def run() -> AgentResponse | None:
            # A user-stopped turn is not an error: log it as cancelled, return a
            # sentinel (None) as the span output, and re-raise below.
            nonlocal cancelled_turn
            try:
                return await self._orchestrator.run_turn(
                    messages=messages,
                    core_prompt_id=core_prompt_id,
                    on_progress=on_progress,
                    context=context,
                    should_cancel=should_cancel,
                )
            except TurnCancelled as cancelled:
                if self.braintrust_logging_enabled:
                    braintrust.current_span().log(
                        output={"cancelled": True}, metadata={"outcome": "cancelled"}
                    )
                cancelled_turn = cancelled
                return None

        if self.braintrust_logging_enabled:
            run = braintrust.traced(name="chat-agent", type="task")(run)

        with conversation_session(context.session_id):
            result = await run()
        if cancelled_turn is not None:
            raise cancelled_turn
        return result

    async def close(self) -> None:
        """Close the service and cleanup resources."""
        await self.sefaria_client.close()


def get_agent_service(is_load_test: bool = False) -> ClaudeAgentService:
    """Create a fresh service instance (one per request)."""
    return ClaudeAgentService(is_load_test=is_load_test)
