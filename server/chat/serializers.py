"""
Serializers for chat API.
"""

import json
import re

from rest_framework import serializers

from .models import ChatMessage
from .V2.personalization import gate as personalization_gate


class MessageContextSerializer(serializers.Serializer):
    """Context information sent with each message."""

    pageUrl = serializers.URLField(required=False, allow_blank=True)
    locale = serializers.CharField(max_length=10, required=False, allow_blank=True)
    clientVersion = serializers.CharField(max_length=20, required=False, allow_blank=True)
    origin = serializers.CharField(max_length=100, required=False, allow_blank=True)
    # Where on the host page the question was asked from, e.g. "search_no_results"
    source = serializers.CharField(max_length=50, required=False, allow_blank=True)
    isStaff = serializers.BooleanField(required=False, default=False)
    labs = serializers.BooleanField(required=False, default=False)
    forceStreamBreakBeforeFinal = serializers.BooleanField(required=False, default=False)
    # Personalization overrides: honoured only by the server-side gate; lenient here so a
    # refused request is ignored rather than rejected.
    personalizationMode = serializers.CharField(max_length=40, required=False)
    personalizationInjection = serializers.CharField(max_length=40, required=False)
    personalizationProfile = serializers.DictField(required=False)
    personalizationSubject = serializers.CharField(max_length=100, required=False)
    # Lab compare's plain arm: the server hides its session only on a lab deployment.
    labCompare = serializers.BooleanField(required=False, default=False)


class IdentitySerializerMixin(serializers.Serializer):
    """Who is asking: a user token (userId) or a logged-out visitor's anonId.

    Exactly one of the two must be sent.
    """

    userId = serializers.CharField(max_length=512, required=False)
    anonId = serializers.UUIDField(required=False)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        has_user = bool(attrs.get("userId"))
        has_anon = bool(attrs.get("anonId"))
        if has_user == has_anon:
            raise serializers.ValidationError("Send exactly one of userId or anonId.")
        return attrs


class PromptSlugsSerializer(serializers.Serializer):
    """Optional core prompt slug override for Braintrust."""

    corePromptSlug = serializers.CharField(max_length=200, required=False, allow_blank=True)
    labs = serializers.BooleanField(required=False, default=False)


class ChatRequestSerializer(IdentitySerializerMixin):
    """Incoming chat message from client."""

    sessionId = serializers.CharField(max_length=100)
    messageId = serializers.CharField(max_length=100)
    timestamp = serializers.DateTimeField()
    text = serializers.CharField(max_length=10000)
    context = MessageContextSerializer(required=False)
    promptSlugs = PromptSlugsSerializer(required=False)
    isLoadTest = serializers.BooleanField(required=False, default=False)


class FeedbackRequestSerializer(IdentitySerializerMixin):
    """User feedback payload for Braintrust logging."""

    SCORE_CHOICES = [("up", "Thumbs up"), ("down", "Thumbs down")]

    traceId = serializers.CharField(max_length=200)
    score = serializers.ChoiceField(choices=SCORE_CHOICES)
    sessionId = serializers.CharField(max_length=100)
    messageId = serializers.CharField(max_length=100)

    # non-required fields
    comment = serializers.CharField(max_length=2000, required=False, allow_blank=True)
    feedbackReason = serializers.CharField(max_length=200, required=False, allow_blank=True)


class RecoveryRequestSerializer(IdentitySerializerMixin):
    """Lookup request for a streamed response that may have been persisted already."""

    sessionId = serializers.CharField(max_length=100)
    messageId = serializers.CharField(max_length=100)


class CancelRequestSerializer(IdentitySerializerMixin):
    """Request to abandon an in-flight turn."""

    sessionId = serializers.CharField(max_length=100)
    messageId = serializers.CharField(max_length=100)


class ClientStreamEventSerializer(IdentitySerializerMixin):
    """Browser-side telemetry for stream failures and recoveries."""

    sessionId = serializers.CharField(max_length=100)
    messageId = serializers.CharField(max_length=100)
    timestamp = serializers.DateTimeField()
    event = serializers.CharField(max_length=100)
    error = serializers.CharField(max_length=2000, required=False, allow_blank=True)
    context = MessageContextSerializer(required=False)


class AnonClaimRequestSerializer(serializers.Serializer):
    """After login: move a logged-out visitor's chats to the user."""

    userId = serializers.CharField(max_length=512)
    anonId = serializers.UUIDField()


# Generous ceilings on the Anthropic-format endpoint: bound the work per request
# without constraining real conversations.
MAX_ANTHROPIC_MESSAGES = 200
MAX_ANTHROPIC_TEXT_CHARS = 200_000
# Content blocks allowed in a single message; empty blocks add no text, so bound the count itself.
MAX_ANTHROPIC_BLOCKS_PER_MESSAGE = 1_000


def _serialized_length(value) -> int:
    return len(json.dumps(value, default=str))


def _message_text_length(content) -> int:
    """Size carried by one message's content: text counts by length, everything else by serialized size."""
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        total = 0
        for block in content:
            if isinstance(block, str):
                total += len(block)
            elif isinstance(block, dict):
                text = block.get("text")
                if block.get("type") == "text" and isinstance(text, str):
                    total += len(text)
                    # Any additional fields on a text block count in full too.
                    extras = {k: v for k, v in block.items() if k not in ("type", "text")}
                    if extras:
                        total += _serialized_length(extras)
                else:
                    # Non-text blocks (tool input/results, images) count by serialized size.
                    total += _serialized_length(block)
            else:
                total += _serialized_length(block)
        return total
    return _serialized_length(content)


class AnthropicRequestSerializer(serializers.Serializer):
    """Anthropic Messages API request format."""

    model = serializers.CharField(max_length=100, required=False)
    max_tokens = serializers.IntegerField(required=False)
    messages = serializers.ListField(
        child=serializers.DictField(),
        min_length=1,
        max_length=MAX_ANTHROPIC_MESSAGES,
    )
    metadata = serializers.DictField(required=False)

    def validate_messages(self, messages):
        for msg in messages:
            content = msg.get("content")
            if isinstance(content, list) and len(content) > MAX_ANTHROPIC_BLOCKS_PER_MESSAGE:
                raise serializers.ValidationError(
                    f"A message may contain at most {MAX_ANTHROPIC_BLOCKS_PER_MESSAGE} content blocks."
                )
        try:
            total_chars = sum(_message_text_length(msg.get("content")) for msg in messages)
        except Exception as exc:
            # Unmeasurable content (excess nesting, unserializable values) is a client error, not a 500.
            raise serializers.ValidationError("Message content could not be measured.") from exc
        if total_chars > MAX_ANTHROPIC_TEXT_CHARS:
            raise serializers.ValidationError(
                f"Total message text exceeds {MAX_ANTHROPIC_TEXT_CHARS} characters."
            )
        return messages


class ChatResponseSerializer(serializers.Serializer):
    """Response to client after processing message."""

    messageId = serializers.CharField()
    sessionId = serializers.CharField()
    timestamp = serializers.DateTimeField()
    markdown = serializers.CharField()


# A `<profile_used>` pair that ends an older answer's text (the line went to its own field then).
# Only a whole pair at the very end goes, as the old splitter took it; text in the middle stays.
STORED_PROFILE_USED = re.compile(
    r"<\s*profile_used\s*>((?:(?!<\s*/?\s*profile_used\s*>).)*)<\s*/\s*profile_used\s*>\s*\Z",
    re.IGNORECASE | re.DOTALL,
)


class HistoryMessageSerializer(serializers.ModelSerializer):
    """Message format for history endpoint."""

    messageId = serializers.CharField(source="message_id")
    sessionId = serializers.CharField(source="session_id")
    userId = serializers.CharField(source="user_id")
    timestamp = serializers.DateTimeField(source="server_timestamp")
    pageUrl = serializers.CharField(source="page_url")
    responseMessageId = serializers.SerializerMethodField()
    appetizerData = serializers.JSONField(source="appetizer_data")
    toolCalls = serializers.JSONField(source="tool_calls_data")
    messageKind = serializers.CharField(source="message_kind")

    processingState = serializers.CharField(source="processing_state")

    class Meta:
        model = ChatMessage
        fields = [
            "messageId",
            "sessionId",
            "userId",
            "role",
            "content",
            "timestamp",
            "processingState",
            "status",
            "pageUrl",
            "responseMessageId",
            "appetizerData",
            "toolCalls",
            "messageKind",
        ]

    def get_responseMessageId(self, obj):
        return obj.response_message.message_id if obj.response_message else None

    def to_representation(self, instance):
        # The personalization notice an answer was shown with, under the same key as the live
        # answer's payload, only when the answer had it; lab only.
        data = super().to_representation(instance)
        if instance.role == "assistant":
            data["content"] = (
                STORED_PROFILE_USED.sub("", data["content"]).rstrip() or data["content"]
            )
        if personalization_gate.lab_enabled() and instance.personalization_shown():
            data["personalizationNotice"] = True
        return data


class HistoryResponseSerializer(serializers.Serializer):
    """Response format for history endpoint."""

    messages = HistoryMessageSerializer(many=True)
    hasMore = serializers.BooleanField()
