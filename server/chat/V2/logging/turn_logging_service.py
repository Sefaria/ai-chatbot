"""Turn logging for V2 chat requests."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from django.utils import timezone

from ...auth import Actor
from ...models import ChatMessage, ChatSession
from ..agent import AgentResponse


@dataclass
class TurnLoggingResult:
    """Result from persisting an assistant response."""

    response_message: ChatMessage
    stats: dict[str, Any]
    # In display order, same rows history reload shows before the final
    # response -- so a live turn's narration stays on screen, not just a
    # conversation loaded afterward.
    narration_messages: list[ChatMessage] = field(default_factory=list)


class TurnLoggingService:
    """Encapsulates DB logging and session updates for a chat turn."""

    @staticmethod
    def _default_title(content: str) -> str:
        return " ".join((content or "").split())[:64]

    def record_error_message(
        self,
        *,
        session_id: str,
        actor: Actor,
        turn_id: str,
        latency_ms: int,
        error_text: str,
    ) -> ChatMessage:
        # The session's current owner, not the actor's: a logged-out visitor's chats
        # may have been claimed by their account while this turn ran.
        owner = (
            ChatSession.objects.filter(session_id=session_id)
            .values_list("user_id", flat=True)
            .first()
        )
        return ChatMessage.objects.create(
            message_id=ChatMessage.generate_message_id(),
            session_id=session_id,
            turn_id=turn_id,
            role=ChatMessage.Role.ASSISTANT,
            content=error_text,
            message_kind=ChatMessage.MessageKind.FINAL_RESPONSE,
            status=ChatMessage.Status.FAILED,
            latency_ms=latency_ms,
            **{**actor.to_db_fields(), **({"user_id": owner} if owner else {})},
        )

    def persist_assistant_response(
        self,
        *,
        user_message: ChatMessage,
        agent_response: AgentResponse,
        latency_ms: int,
        model_name: str,
        personalization: dict | None = None,
    ) -> TurnLoggingResult:
        # The question's current owner: a logged-out visitor's chats may have been
        # claimed by their account while this answer was generated.
        user_message.refresh_from_db(fields=["user_id"])
        status = (
            ChatMessage.Status.REFUSED if agent_response.refused else ChatMessage.Status.SUCCESS
        )
        # Narration rows first, so their server_timestamp (the only ordering
        # signal between same-turn rows) sorts before the final response.
        # They carry none of the turn's aggregate metrics -- those stay on the
        # final row only, so summed session totals aren't double-counted.
        narration_messages = [
            ChatMessage.objects.create(
                message_id=ChatMessage.generate_message_id(),
                session_id=user_message.session_id,
                user_id=user_message.user_id,
                turn_id=user_message.turn_id,
                role=ChatMessage.Role.ASSISTANT,
                content=segment,
                message_kind=ChatMessage.MessageKind.NARRATION,
                model_name=model_name,
                status=status,
            )
            for segment in agent_response.narration_segments
        ]

        response_message = ChatMessage.objects.create(
            message_id=ChatMessage.generate_message_id(),
            session_id=user_message.session_id,
            user_id=user_message.user_id,
            turn_id=user_message.turn_id,
            role=ChatMessage.Role.ASSISTANT,
            content=agent_response.content,
            message_kind=ChatMessage.MessageKind.FINAL_RESPONSE,
            latency_ms=latency_ms,
            llm_calls=agent_response.llm_calls,
            tool_calls_count=len(agent_response.tool_calls),
            tool_calls_data=agent_response.tool_calls,
            model_name=model_name,
            status=status,
            input_tokens=agent_response.input_tokens,
            output_tokens=agent_response.output_tokens,
            cache_creation_tokens=agent_response.cache_creation_tokens,
            cache_read_tokens=agent_response.cache_read_tokens,
            total_cost_usd=agent_response.total_cost_usd,
            personalization=personalization or None,
        )

        user_message.response_message = response_message
        user_message.latency_ms = latency_ms
        user_message.save(update_fields=["response_message", "latency_ms"])

        stats = self.build_stats(agent_response=agent_response, latency_ms=latency_ms)
        return TurnLoggingResult(
            response_message=response_message, stats=stats, narration_messages=narration_messages
        )

    def update_session_success(
        self,
        *,
        session: ChatSession,
        user_message: ChatMessage,
        agent_response: AgentResponse,
        summary_text: str | None,
    ) -> None:
        update_fields = [
            "message_count",
            "turn_count",
            "last_activity",
            "total_tool_calls",
            "total_input_tokens",
            "total_output_tokens",
            "total_cost_usd",
        ]

        session.message_count = ChatMessage.objects.filter(
            session_id=user_message.session_id
        ).count()
        # A refused question isn't a turn (as in _compute_turn_count), so it doesn't
        # count toward the conversation's max-prompts.
        if not agent_response.refused:
            session.turn_count = (session.turn_count or 0) + 1
        session.total_tool_calls = (session.total_tool_calls or 0) + len(agent_response.tool_calls)
        if agent_response.input_tokens is not None:
            total_prompt = (
                agent_response.input_tokens
                + (agent_response.cache_read_tokens or 0)
                + (agent_response.cache_creation_tokens or 0)
            )
            session.total_input_tokens = (session.total_input_tokens or 0) + total_prompt
        if agent_response.output_tokens:
            session.total_output_tokens = (
                session.total_output_tokens or 0
            ) + agent_response.output_tokens
        if agent_response.total_cost_usd is not None:
            from decimal import Decimal

            session.total_cost_usd = (session.total_cost_usd or Decimal(0)) + Decimal(
                str(agent_response.total_cost_usd)
            )
        if summary_text is not None:
            session.conversation_summary = summary_text
            session.summary_updated_at = timezone.now()
            update_fields.extend(["conversation_summary", "summary_updated_at"])
        if agent_response.sdk_session_id:
            session.sdk_session_id = agent_response.sdk_session_id
            update_fields.append("sdk_session_id")
        if not session.title:
            session.title = self._default_title(user_message.content)
            session.title_updated_at = timezone.now()
            update_fields.extend(["title", "title_updated_at"])
        session.save(update_fields=update_fields)

    def finalize_success(
        self,
        *,
        session: ChatSession,
        user_message: ChatMessage,
        agent_response: AgentResponse,
        latency_ms: int,
        model_name: str,
        summary_text: str,
    ) -> TurnLoggingResult:
        result = self.persist_assistant_response(
            user_message=user_message,
            agent_response=agent_response,
            latency_ms=latency_ms,
            model_name=model_name,
        )

        self.update_session_success(
            session=session,
            user_message=user_message,
            agent_response=agent_response,
            summary_text=summary_text,
        )

        return result

    @staticmethod
    def build_stats(*, agent_response: AgentResponse, latency_ms: int) -> dict[str, Any]:
        stats: dict[str, Any] = {
            "llmCalls": agent_response.llm_calls,
            "toolCalls": len(agent_response.tool_calls),
            "latencyMs": latency_ms,
        }
        if agent_response.input_tokens is not None:
            # Total prompt tokens = base + cache_read + cache_creation.
            # Anthropic's raw input_tokens excludes cached tokens.
            stats["inputTokens"] = (
                agent_response.input_tokens
                + (agent_response.cache_read_tokens or 0)
                + (agent_response.cache_creation_tokens or 0)
            )
        if agent_response.output_tokens is not None:
            stats["outputTokens"] = agent_response.output_tokens
        if agent_response.cache_read_tokens is not None:
            stats["cacheReadTokens"] = agent_response.cache_read_tokens
        if agent_response.cache_creation_tokens is not None:
            stats["cacheCreationTokens"] = agent_response.cache_creation_tokens
        if agent_response.total_cost_usd is not None:
            stats["totalCostUsd"] = agent_response.total_cost_usd
        return stats

    @staticmethod
    def build_stats_from_message(message: ChatMessage) -> dict[str, Any]:
        stats: dict[str, Any] = {
            "llmCalls": message.llm_calls,
            "toolCalls": message.tool_calls_count or len(message.tool_calls_data or []),
            "latencyMs": message.latency_ms,
        }
        if message.input_tokens is not None:
            stats["inputTokens"] = (
                message.input_tokens
                + (message.cache_read_tokens or 0)
                + (message.cache_creation_tokens or 0)
            )
        if message.output_tokens is not None:
            stats["outputTokens"] = message.output_tokens
        if message.cache_read_tokens is not None:
            stats["cacheReadTokens"] = message.cache_read_tokens
        if message.cache_creation_tokens is not None:
            stats["cacheCreationTokens"] = message.cache_creation_tokens
        if message.total_cost_usd is not None:
            stats["totalCostUsd"] = float(message.total_cost_usd)
        return stats


_logging_service: TurnLoggingService | None = None


def get_turn_logging_service() -> TurnLoggingService:
    """Get a singleton logging service instance."""
    global _logging_service
    if _logging_service is None:
        _logging_service = TurnLoggingService()
    return _logging_service
