"""Braintrust span logging helpers for agent turns."""

from __future__ import annotations

from typing import Any

from ..origin import DEFAULT_ORIGIN, PROD_ORIGINS
from .contracts import MessageContext
from .helpers import extract_refs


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
        span_metadata: dict[str, Any] = {"model": model}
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
    ) -> None:
        bt_span.log(
            metadata={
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
            metadata={"status": "error", "error": error_str},
        )

    def log_link_validation(self, *, bt_span: Any, summary: dict[str, Any]) -> None:
        bt_span.log(metadata=summary)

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
