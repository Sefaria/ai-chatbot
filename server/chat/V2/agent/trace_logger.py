"""Braintrust span logging helpers for agent turns."""

from __future__ import annotations

from typing import Any

from ..origin import DEFAULT_ORIGIN, PROD_ORIGINS
from .contracts import MessageContext
from .helpers import extract_refs


def detect_language(text: str) -> str:
    """Return "he" when the text contains Hebrew letters, else "en"."""
    return "he" if any("\u05d0" <= ch <= "\u05ea" for ch in text) else "en"


class BraintrustTraceLogger:
    """Builds and emits Braintrust span log payloads."""

    def log_input(
        self,
        *,
        bt_span: Any,
        user_message: str,
        context: MessageContext,
        model: str,
    ) -> None:
        span_input: dict[str, Any] = {"message": user_message}
        if context.page_url:
            span_input["page_url"] = context.page_url
        if context.summary_text:
            span_input["summary"] = context.summary_text
        span_metadata: dict[str, Any] = {
            "model": model,
            "language": detect_language(user_message),
        }
        if context.session_id:
            span_metadata["session_id"] = context.session_id
        if context.origin:
            span_metadata["origin"] = context.origin
        if context.is_staff:
            span_metadata["is_staff"] = True
        if context.user_id:
            span_metadata["user_id"] = context.user_id
        if context.turn_number is not None:
            span_metadata["turn_number"] = context.turn_number

        # Tag non-prod traces with "dev" so they can be filtered in Braintrust.
        # The tag should only ever be "dev" (DEFAULT_ORIGIN) — not the caller's origin value.
        is_prod = context.origin in PROD_ORIGINS if context.origin else False
        # Positive filter for the Braintrust Topics automation: real production,
        # non-staff traffic. Blocked, failed and fallback turns clear it later.
        span_metadata["topics_eligible"] = is_prod and not context.is_staff
        bt_span.log(
            input=span_input,
            metadata=span_metadata,
            **({} if is_prod else {"tags": [DEFAULT_ORIGIN]}),
        )

    def log_prompt_metadata(
        self,
        *,
        bt_span: Any,
        core_prompt_id: str,
        core_prompt_version: str,
        system_prompt_in_options: bool,
        summary_included: bool,
        route: str,
        effective_model: str | None = None,
    ) -> None:
        bt_span.log(
            metadata={
                "effective_model": effective_model,
                "core_prompt_id": core_prompt_id,
                "core_prompt_version": core_prompt_version,
                "core_prompt_in_options": system_prompt_in_options,
                "summary_included": summary_included,
                "route": route,
            }
        )

    def log_tool_surface(self, *, bt_span: Any, tool_surface_ok: bool | None) -> None:
        # True, False, or None when the init message never arrived and nothing was checked.
        bt_span.log(metadata={"tool_surface_ok": tool_surface_ok})

    def log_error(self, *, bt_span: Any, exc: Exception, latency_ms: int) -> None:
        error_str = str(exc)
        bt_span.log(
            output=error_str,
            metrics={"latency_ms": latency_ms},
            metadata={
                "status": "error",
                "error": error_str,
                "error_kind": type(exc).__name__,
                "topics_eligible": False,
            },
        )

    def log_ineligible(self, *, bt_span: Any) -> None:
        """Clear the Topics flag for a turn that was cancelled or ended in an exception."""
        bt_span.log(metadata={"topics_eligible": False})

    def log_agent_session(self, *, bt_span: Any, agent_session_id: str | None) -> None:
        """Record the Claude Agent run id; metadata.session_id stays the conversation id.

        This is the only writer of agent_session_id on the chat-agent root span;
        the span guard's remap covers the SDK's own spans, which the root is not.
        """
        if agent_session_id:
            bt_span.log(metadata={"agent_session_id": agent_session_id})

    def log_link_validation(
        self,
        *,
        bt_span: Any,
        status: str,
        repair_attempts: int = 0,
        issue_count: int = 0,
        summary: dict[str, Any] | None = None,
    ) -> None:
        """status is "pass", "repaired", "stripped" or "fallback" (no answer at all)."""
        metadata: dict[str, Any] = {
            **(summary or {}),
            "link_validation": status,
            "link_repair_attempts": repair_attempts,
            "link_issue_count": issue_count,
        }
        if status == "fallback":
            metadata["topics_eligible"] = False
        bt_span.log(metadata=metadata)

    def log_success(
        self,
        *,
        bt_span: Any,
        content: str,
        tool_calls: list[dict[str, Any]],
        metrics: dict[str, Any],
    ) -> None:
        refs = extract_refs(tool_calls)
        span_output: dict[str, Any] = {
            "content": content,
            "ref_count": len(refs),
            "tool_count": len(tool_calls),
        }
        span_metadata: dict[str, Any] = {
            "refs": refs,
            "tool_calls": tool_calls,
        }
        bt_span.log(output=span_output, metrics=metrics, metadata=span_metadata)
