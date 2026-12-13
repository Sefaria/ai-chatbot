"""Turn orchestration for the V2 Claude agent runtime."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

from braintrust import current_span
from django.conf import settings

from ..prompts.prompt_fragments import (
    ERROR_FALLBACK_MESSAGE,
    SECTION_SEPARATOR,
)
from .contracts import (
    AgentProgressUpdate,
    AgentResponse,
    CancelCheck,
    ConversationMessage,
    MessageContext,
    TurnCancelled,
)
from .guardrail_gate import DefaultGuardrailGate
from .metrics_mapper import build_agent_response, build_braintrust_metrics, map_usage
from .progress import ProgressEmitter
from .prompt_pipeline import build_turn_prompt
from .response_link_validator import (
    ResponseLinkValidator,
    extract_hrefs,
    format_link_validation_issues,
    strip_links,
)
from .router import Router
from .sdk_options_builder import SDKOptionsBuilder
from .sdk_runner import ClaudeSDKRunner
from .tool_runtime import ToolRuntime
from .tool_schemas import get_tools_for_labs
from .trace_logger import BraintrustTraceLogger

MAX_RESPONSE_LINK_REPAIR_ATTEMPTS = 1

logger = logging.getLogger("chat.agent")


def repair_options(options: Any, *, spent_usd: float | None) -> Any:
    """Options for the link-repair rerun: fewer turns, and only the budget the turn has left."""
    changes: dict[str, Any] = {"max_turns": settings.AGENT_REPAIR_MAX_TURNS}
    budget = getattr(options, "max_budget_usd", None)
    if budget is not None:
        changes["max_budget_usd"] = max(budget - (spent_usd or 0.0), 0.0)
    if not dataclasses.is_dataclass(options):
        return options
    return dataclasses.replace(options, **changes)


LINK_REPAIR_INSTRUCTION = """The draft response below contains links that failed deterministic validation.

Rejected links (not returned by any tool; never use these again):
{issues}

Fix only these links and keep the rest of the response as it is. For each rejected link, find the real source with the search or lookup tools and link that, or, if you cannot find it, drop the link and name the source in plain words. Final response rules:
- Do not include non-Sefaria links.
- Sefaria topic, sheet, search, and other app-page links are allowed.
- Sefaria text/source links must be valid text refs. Use validate_refs if you need to check a ref before linking it.
- Return only the corrected final response HTML, with no explanation of this validation step.

Draft response:
{draft_response}
"""

# How link validation ended: the final payload's `link_validation`.
LINK_PASS = "pass"
LINK_REPAIRED = "repaired"
LINK_STRIPPED = "stripped"
LINK_FALLBACK = "fallback"


class TurnOrchestrator:
    """Coordinates a single turn: guardrail -> prompt -> tools -> SDK -> metrics."""

    def __init__(
        self,
        *,
        model: str,
        mcp_server_name: str,
        prompt_service: Any,
        create_mcp_server: Callable[..., Any],
        tool_runtime: ToolRuntime,
        options_builder: SDKOptionsBuilder,
        sdk_runner: ClaudeSDKRunner,
        guardrail_gate: DefaultGuardrailGate,
        router: Router,
        trace_logger: BraintrustTraceLogger,
        logging_enabled: bool = True,
    ):
        self.model = model
        self.mcp_server_name = mcp_server_name
        self.prompt_service = prompt_service
        self.create_mcp_server = create_mcp_server
        self.tool_runtime = tool_runtime
        self.options_builder = options_builder
        self.sdk_runner = sdk_runner
        self.guardrail_gate = guardrail_gate
        self.router = router
        self.trace_logger = trace_logger
        self.logging_enabled = logging_enabled

    @staticmethod
    async def _validate_links(bt_span, validator, output):
        """Run the link validator inside its own span so its time shows in the trace."""
        span = bt_span.start_span(name="link_validator", type="task")
        try:
            result = await validator.validate_response(output)
            span.log(
                output={"valid": result.is_valid, "issue_count": len(result.issues)},
            )
            return result
        finally:
            span.end()

    async def run_turn(self, **kwargs: Any) -> AgentResponse:
        """Run one turn; a cancelled or crashed turn is never Topics-eligible."""
        try:
            return await self._run_turn(**kwargs)
        except BaseException:
            self.trace_logger.log_ineligible(bt_span=current_span())
            raise

    async def _run_turn(
        self,
        *,
        messages: list[ConversationMessage],
        core_prompt_id: str | None,
        on_progress: Callable[[AgentProgressUpdate], None] | None,
        context: MessageContext,
        should_cancel: CancelCheck | None = None,
    ) -> AgentResponse:
        start_time = time.time()
        # The tracing guard (tracing_guard.py) ensures start_span returns
        # NOOP_SPAN in load-test threads, so current_span() is safe to call
        # unconditionally here.
        bt_span = current_span()
        emitter = ProgressEmitter(on_progress)

        def raise_if_cancelled() -> None:
            """Checkpoint between phases, so a cancel is honoured even while
            the turn is between LLM calls rather than inside the SDK loop."""
            if should_cancel and should_cancel():
                raise TurnCancelled()

        raise_if_cancelled()

        last_user_message = next(
            (message.content for message in reversed(messages) if message.role == "user"),
            "",
        )

        self.trace_logger.log_input(
            bt_span=bt_span,
            user_message=last_user_message,
            context=context,
            model=self.model,
        )

        # The router needs only the user message and fails open, so it runs
        # alongside the guardrail. A block discards the router result.
        router_task = asyncio.ensure_future(
            self.router.run_router(bt_span, last_user_message, messages)
        )
        try:
            guardrail_response = await self.guardrail_gate.run_guardrail(
                bt_span=bt_span,
                user_message=last_user_message,
                context=context,
                start_time=start_time,
            )
            if guardrail_response:
                # The guardrail may have been in flight when the user stopped, and
                # this early return would otherwise skip every later checkpoint.
                raise_if_cancelled()
                return guardrail_response

            raise_if_cancelled()
            router_prompt_id, route, messages = await router_task
        finally:
            if not router_task.done():
                router_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await router_task
        if router_prompt_id:
            core_prompt_id = router_prompt_id

        raise_if_cancelled()

        # Fetch the response-format prompt and pass it as a template variable.
        # Braintrust prompts that include {{response_format}} will get it substituted.
        response_format = self.prompt_service.get_core_prompt(
            prompt_id=settings.RESPONSE_FORMAT_PROMPT_SLUG
        )
        core_prompt = self.prompt_service.get_core_prompt(
            prompt_id=core_prompt_id,
            build_vars={"response_format": response_format.text},
        )

        prompt_result = build_turn_prompt(
            messages=messages,
            core_prompt=core_prompt.text,
            context=context,
        )

        tool_calls_list: list[dict[str, Any]] = []
        tools = get_tools_for_labs(context.labs)
        sdk_tools = self.tool_runtime.build_sdk_tools(
            tool_schemas=tools,
            context=context,
            emit=emitter.emit,
            tool_calls_list=tool_calls_list,
        )
        allowed_tools = [
            f"mcp__{self.mcp_server_name}__{tool_schema['name']}" for tool_schema in tools
        ]
        mcp_server = self.create_mcp_server(
            name=self.mcp_server_name,
            version="1.0.0",
            tools=sdk_tools,
        )

        system_prompt = prompt_result.system_prompt

        options, system_prompt_in_options = self.options_builder.build(
            system_prompt=system_prompt,
            mcp_server=mcp_server,
            allowed_tools=allowed_tools,
        )
        self.trace_logger.log_prompt_metadata(
            bt_span=bt_span,
            core_prompt_id=core_prompt.prompt_id,
            core_prompt_version=core_prompt.version,
            system_prompt_in_options=system_prompt_in_options,
            summary_included=prompt_result.summary_included,
            route=route,
            effective_model=self.model,
        )

        # Avoid sending the full prompt text if it's already included in the options
        # (e.g. via a system prompt) to save tokens and improve trace clarity.
        prompt_text = (
            prompt_result.full_prompt if not system_prompt_in_options else prompt_result.user_prompt
        )

        emitter.emit(AgentProgressUpdate(type="status", text="Thinking..."))
        synthesis_status_emitted = False

        def emit_synthesis_status_once():
            # Fires once, right before the first text delta of the model's
            # final answer -- used only for the time-to-first-final-token
            # metric below. Narration (any text before that point) streams
            # to the client too; see emit_content_delta.
            nonlocal synthesis_status_emitted
            if synthesis_status_emitted:
                return
            synthesis_status_emitted = True
            emitter.emit(AgentProgressUpdate(type="status", text="Synthesizing response..."))

        def emit_content_delta(delta: str):
            # Stream every delta, narration included.
            emitter.emit(AgentProgressUpdate(type="content_delta", text=delta))

        try:
            sdk_start_time = time.time()
            sdk_result = await self.sdk_runner.run(
                options=options,
                prompt_text=prompt_text,
                on_text_delta=emit_content_delta,
                on_first_final_text_delta=emit_synthesis_status_once,
                should_cancel=should_cancel,
            )
        except TurnCancelled:
            # A user stopping the turn is not a failure; don't log it as one.
            raise
        except Exception as exc:
            latency_ms = int((time.time() - start_time) * 1000)
            self.trace_logger.log_error(bt_span=bt_span, exc=exc, latency_ms=latency_ms)
            raise

        if sdk_result.stop_reason:
            logger.warning("Agent run ended early: %s", sdk_result.stop_reason)
        self.trace_logger.log_tool_surface(
            bt_span=bt_span, tool_surface_ok=sdk_result.tool_surface_ok
        )
        self.trace_logger.log_agent_session(
            bt_span=bt_span, agent_session_id=sdk_result.agent_session_id
        )
        emit_synthesis_status_once()
        # The streamed answer text is complete; link validation and saving
        # still follow, but the client can stop showing "Writing…" now.
        emitter.emit(AgentProgressUpdate(type="content_done"))
        raise_if_cancelled()

        validator = ResponseLinkValidator(self.tool_runtime.tool_executor.client)

        async def run_repair(instruction: str):
            repair_result = await self.sdk_runner.run(
                options=repair_options(options, spent_usd=sdk_result.total_cost_usd),
                prompt_text=prompt_text + SECTION_SEPARATOR + instruction,
                on_first_final_text_delta=emit_synthesis_status_once,
                should_cancel=should_cancel,
            )
            sdk_result.llm_call_count += repair_result.llm_call_count
            if repair_result.total_cost_usd is not None:
                sdk_result.total_cost_usd = (sdk_result.total_cost_usd or 0.0) + (
                    repair_result.total_cost_usd or 0.0
                )
            if repair_result.trace_id:
                sdk_result.trace_id = repair_result.trace_id
            return repair_result

        output, validation_result, link_validation = await self.recover_links(
            validator=SimpleNamespace(
                validate_response=lambda text: self._validate_links(bt_span, validator, text)
            ),
            draft=sdk_result.final_text.strip(),
            run_repair=run_repair,
            emitter=emitter,
            raise_if_cancelled=raise_if_cancelled,
        )
        self.trace_logger.log_link_validation(
            bt_span=bt_span,
            status=link_validation,
            issue_count=len(validation_result.issues),
            summary=validation_result.trace_summary(),
        )

        latency_ms = int((time.time() - start_time) * 1000)
        trace_id = sdk_result.trace_id or bt_span.id
        usage = map_usage(sdk_result.usage)
        time_to_first_final_response_token = None
        if sdk_result.first_final_text_delta_elapsed_s is not None:
            time_to_first_final_response_token = (
                sdk_start_time - start_time + sdk_result.first_final_text_delta_elapsed_s
            )
        metrics = build_braintrust_metrics(
            latency_ms=latency_ms,
            tool_count=len(tool_calls_list),
            llm_call_count=sdk_result.llm_call_count,
            usage=usage,
            total_cost_usd=sdk_result.total_cost_usd,
            time_to_first_final_response_token=time_to_first_final_response_token,
        )
        self.trace_logger.log_success(
            bt_span=bt_span,
            content=output,
            tool_calls=tool_calls_list,
            metrics=metrics,
        )

        return build_agent_response(
            content=output,
            tool_calls=tool_calls_list,
            latency_ms=latency_ms,
            model=self.model,
            trace_id=trace_id,
            llm_call_count=sdk_result.llm_call_count,
            usage=usage,
            total_cost_usd=sdk_result.total_cost_usd,
            narration_segments=sdk_result.narration_segments,
            replaced=link_validation != LINK_PASS,
            link_validation=link_validation,
        )

    async def recover_links(
        self,
        *,
        validator: ResponseLinkValidator,
        draft: str,
        run_repair: Callable[[str], Any],
        emitter: ProgressEmitter,
        raise_if_cancelled: Callable[[], None],
    ) -> tuple[str, Any, str]:
        """Validate the draft's links; fix only the failing ones, never the whole answer.

        Returns (final text, last validation result, link_validation status). A rejection
        emits `validation_failed` first, then the repair runs with the rejected refs named
        and banned. If the repaired text still fails, only the bad links are unlinked to
        plain text. The apology is reserved for a turn that produced no answer at all.
        """
        if not draft:
            return ERROR_FALLBACK_MESSAGE, await validator.validate_response(""), LINK_FALLBACK

        output = draft
        validation_result = await validator.validate_response(output)
        if validation_result.grounded:
            return output, validation_result, LINK_PASS

        repair_attempts = 0
        while (
            not validation_result.is_valid and repair_attempts < MAX_RESPONSE_LINK_REPAIR_ATTEMPTS
        ):
            # Link validation resolves every ref in the answer over the network,
            # so this is a multi-second gap late in the turn: exactly when a
            # waiting user gives up and hits stop.
            raise_if_cancelled()

            repair_attempts += 1
            emitter.emit(
                AgentProgressUpdate(
                    type="validation_failed",
                    rejected_hrefs=[issue.href for issue in validation_result.issues],
                    stage="repairing",
                )
            )
            repair_result = await run_repair(
                LINK_REPAIR_INSTRUCTION.format(
                    issues=format_link_validation_issues(validation_result.issues),
                    draft_response=output,
                )
            )
            repaired = repair_result.final_text.strip()
            if not repaired:
                break  # keep the draft, so the bad links can be stripped from it
            output = repaired
            validation_result = await validator.validate_response(output)

        if validation_result.grounded:
            return output, validation_result, LINK_REPAIRED

        # A link that is rejected, or that could not be verified (Sefaria down after a
        # retry), never ships as a clickable link: it becomes plain text.
        unlinked = [issue.href for issue in validation_result.issues] + validation_result.unverified
        output = strip_links(output, unlinked)
        # Re-check locally, with no second network lookup: the links the first pass verified
        # stay as they are, and only a link that was already bad can still be present.
        bad = {href.strip() for href in unlinked}
        leftover = [href for href in extract_hrefs(output) if href in bad]
        if leftover:
            output = strip_links(output, leftover)
        return output, validation_result, LINK_STRIPPED
