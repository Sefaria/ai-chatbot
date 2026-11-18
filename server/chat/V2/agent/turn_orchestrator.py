"""Turn orchestration for the V2 Claude agent runtime."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from braintrust import current_span
from django.conf import settings

from ..personalization.profile_used import only_tags, split_profile_used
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
from .prompt_pipeline import build_native_turn_prompt, build_turn_prompt
from .response_link_validator import ResponseLinkValidator, format_link_validation_issues
from .router import Router
from .sdk_options_builder import SDKOptionsBuilder
from .sdk_runner import ClaudeSDKRunner
from .tool_runtime import ToolRuntime
from .tool_schemas import get_tools_for_labs
from .trace_logger import BraintrustTraceLogger

logger = logging.getLogger("chat.agent")

MAX_RESPONSE_LINK_REPAIR_ATTEMPTS = 1
LINK_REPAIR_INSTRUCTION = """The draft response below contains links that failed deterministic validation.

Problematic links:
{issues}

Rewrite the response for the user. Preserve the useful substance, but remove or replace the problematic links. Final response rules:
- Do not include non-Sefaria links.
- Sefaria topic, sheet, search, and other app-page links are allowed.
- Sefaria text/source links must be valid text refs. Use validate_refs if you need to check a ref before linking it.
- Return only the corrected final response HTML, with no explanation of this validation step.

Draft response:
{draft_response}
"""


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
        session_store: Any = None,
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
        self.session_store = session_store

    async def run_turn(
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
        router_prompt_id, route, messages = await self.router.run_router(
            bt_span, last_user_message, messages
        )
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

        # Native multi-turn: resume the stored SDK session so the model sees the
        # full prior conversation, tool results included.
        resume = context.sdk_resume_session_id if self.session_store else None
        # Spike-only: where Profile/Instructions go on native turns (see build_native_turn_prompt).
        profile_placement = getattr(settings, "PERSONALIZATION_PROFILE_PLACEMENT", "system")

        def native_prompt(include_summary: bool):
            return build_native_turn_prompt(
                messages=messages,
                core_prompt=core_prompt.text,
                context=context,
                include_summary=include_summary,
                profile_placement=profile_placement,
            )

        if self.session_store:
            # A resumed session already holds the history; the summary is only
            # needed when starting fresh.
            prompt_result = native_prompt(include_summary=resume is None)
        else:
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

        system_prompt = prompt_result.full_prompt

        def build_options(resume: str | None) -> tuple[Any, bool]:
            return self.options_builder.build(
                system_prompt=system_prompt,
                mcp_server=mcp_server,
                allowed_tools=allowed_tools,
                session_store=self.session_store,
                resume=resume,
            )

        options, system_prompt_in_options = build_options(resume)
        self.trace_logger.log_prompt_metadata(
            bt_span=bt_span,
            core_prompt_id=core_prompt.prompt_id,
            core_prompt_version=core_prompt.version,
            system_prompt_in_options=system_prompt_in_options,
            summary_included=prompt_result.summary_included,
            route=route,
            sdk_resumed=resume is not None,
        )
        if self.session_store:
            bt_span.log(metadata={"profile_placement": profile_placement})

        # Avoid sending the full prompt text if it's already included in the options
        # (e.g. via a system prompt) to save tokens and improve trace clarity.
        prompt_text = (
            prompt_result.full_prompt
            if not system_prompt_in_options
            else prompt_result.conversation_text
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

        sdk_start_time = time.time()
        try:
            try:
                sdk_result = await self.sdk_runner.run(
                    options=options,
                    prompt_text=prompt_text,
                    on_text_delta=emit_content_delta,
                    on_first_final_text_delta=emit_synthesis_status_once,
                    should_cancel=should_cancel,
                )
            except TurnCancelled:
                raise
            except Exception:
                if resume is None:
                    raise
                # A lost or unreadable transcript must not break the conversation:
                # fall back to a fresh session (the summary still carries context).
                logger.warning(
                    "Resuming SDK session %s failed; starting a fresh session",
                    resume,
                    exc_info=True,
                )
                bt_span.log(metadata={"sdk_resume_failed": True})
                fallback = native_prompt(include_summary=True)
                system_prompt = fallback.full_prompt
                options, _ = build_options(None)
                prompt_text = fallback.conversation_text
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
        sdk_session_id = sdk_result.session_id if self.session_store else None
        if sdk_result.compaction_count:
            bt_span.log(metadata={"sdk_compactions": sdk_result.compaction_count})

        emit_synthesis_status_once()
        # The streamed answer text is complete; link validation and saving
        # still follow, but the client can stop showing "Writing…" now.
        emitter.emit(AgentProgressUpdate(type="content_done"))
        raise_if_cancelled()

        validator = ResponseLinkValidator(self.tool_runtime.tool_executor.client)
        # The model's `<profile_used>` line comes from the draft; a link repair whose text ends in a
        # valid tag replaces it, and one without keeps the draft's line (repair rewrites links, not
        # the line). Only a tag that ends a text is taken off (before link repair, the trace, the
        # saved message and the payload); anything else stays as written. Only a turn that asked
        # for the line is split. No line goes with the fallback message.
        ask_profile_used = bool(context.ask_profile_used)

        def split_draft(text: str) -> tuple[str, str | None]:
            text = text.strip()
            if not ask_profile_used:
                return text, None
            body, line = split_profile_used(text)
            if not body:
                # The model wrapped the whole answer in the tag: keep it as written (never the
                # fallback), unless there is nothing but empty tags.
                return ("" if only_tags(text) else text), None
            return body, line

        output, profile_used = split_draft(sdk_result.final_text)
        output = output or ERROR_FALLBACK_MESSAGE
        validation_result = await validator.validate_response(output)
        repair_attempts = 0

        while (
            not validation_result.is_valid and repair_attempts < MAX_RESPONSE_LINK_REPAIR_ATTEMPTS
        ):
            # Link validation resolves every ref in the answer over the network,
            # one at a time, so this is a multi-second gap late in the turn —
            # exactly when a waiting user gives up and hits stop. Without this
            # the repair prompt is still assembled and handed to the runner.
            raise_if_cancelled()

            repair_attempts += 1
            emitter.emit(AgentProgressUpdate(type="status", text="Repairing response links..."))
            repair_instruction = LINK_REPAIR_INSTRUCTION.format(
                issues=format_link_validation_issues(validation_result.issues),
                draft_response=output,
            )
            if sdk_session_id:
                # Continue the session so the stored transcript ends with the
                # repaired answer the user actually sees.
                repair_options, _ = build_options(sdk_session_id)
                repair_prompt = repair_instruction
            else:
                repair_options = options
                repair_prompt = prompt_text + SECTION_SEPARATOR + repair_instruction
            repair_result = await self.sdk_runner.run(
                options=repair_options,
                prompt_text=repair_prompt,
                on_first_final_text_delta=emit_synthesis_status_once,
                should_cancel=should_cancel,
            )
            # The repaired text replaces the draft; its own valid trailing tag wins, otherwise the
            # line already validated from the draft stays.
            output, repaired_line = split_draft(repair_result.final_text)
            profile_used = repaired_line or profile_used
            output = output or ERROR_FALLBACK_MESSAGE
            validation_result = await validator.validate_response(output)
            sdk_result.llm_call_count += repair_result.llm_call_count
            if repair_result.total_cost_usd is not None:
                sdk_result.total_cost_usd = (sdk_result.total_cost_usd or 0.0) + (
                    repair_result.total_cost_usd or 0.0
                )
            if repair_result.trace_id:
                sdk_result.trace_id = repair_result.trace_id
            if sdk_session_id and repair_result.session_id:
                sdk_session_id = repair_result.session_id

        if not validation_result.is_valid:
            output = ERROR_FALLBACK_MESSAGE
        if output == ERROR_FALLBACK_MESSAGE:
            # No line under the error message.
            profile_used = None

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
            profile_used=profile_used,
        )

        response = build_agent_response(
            content=output,
            tool_calls=tool_calls_list,
            latency_ms=latency_ms,
            model=self.model,
            trace_id=trace_id,
            llm_call_count=sdk_result.llm_call_count,
            usage=usage,
            total_cost_usd=sdk_result.total_cost_usd,
            narration_segments=sdk_result.narration_segments,
            profile_used=profile_used,
            sdk_session_id=sdk_session_id,
        )
        try:
            response.span_export = bt_span.export()
        except Exception:
            response.span_export = None
        return response
