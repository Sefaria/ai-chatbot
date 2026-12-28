"""Request bodies of the research API, and the one shape every run answer has."""

import json

from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers

from . import lead, limits
from .models import ResearchRelayTurn, ResearchRun
from .sources import SEARCHES, SOURCES

MAX_QUESTION_CHARS = 4000
# A plan line is a step: its title, then a "- " line for each question under it.
MAX_PLAN_LINES = 8
MAX_PLAN_LINE_CHARS = 760
MAX_PLAN_REPORT_CHARS = 600
MAX_RUN_TITLE_CHARS = 80
# What one answer of the person's account may hold
MAX_ANSWER_CHARS = 500_000
MAX_TOOL_CALLS = 64
MAX_ARGUMENTS_CHARS = 200_000
MAX_TOKEN_COUNT = 100_000_000


class CreateRunSerializer(serializers.Serializer):
    sessionId = serializers.CharField(max_length=100)
    messageId = serializers.CharField(max_length=100)
    text = serializers.CharField(max_length=MAX_QUESTION_CHARS)
    locale = serializers.CharField(max_length=10, required=False, allow_blank=True, default="")


class RunStatusSerializer(serializers.Serializer):
    after = serializers.IntegerField(min_value=0, required=False, default=0)


class AnswerSerializer(serializers.Serializer):
    """The reply to the clarifying question: `text`, or `skip`."""

    text = serializers.CharField(max_length=MAX_QUESTION_CHARS, required=False)
    skip = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs):
        if bool(attrs.get("text")) == attrs["skip"]:
            raise serializers.ValidationError("Send exactly one of text or skip.")
        return attrs


class StartSerializer(serializers.Serializer):
    plan = serializers.ListField(
        child=serializers.CharField(max_length=MAX_PLAN_LINE_CHARS),
        min_length=1,
        max_length=MAX_PLAN_LINES,
        required=False,
    )
    plan_report = serializers.CharField(
        max_length=MAX_PLAN_REPORT_CHARS, required=False, allow_blank=True
    )
    # "wallet" and the account's name, for a research on the person's own AI account. Checked
    # in the view, after the gate, so that others learn nothing from a refusal.
    provider = serializers.CharField(max_length=10, required=False)
    account = serializers.CharField(max_length=60, required=False)


def _storable(value) -> None:
    """The database takes neither a zero byte nor half of a character pair."""
    if isinstance(value, str):
        if "\x00" in value or any("\ud800" <= char <= "\udfff" for char in value):
            raise serializers.ValidationError("Holds characters that cannot be stored.")
    elif isinstance(value, dict):
        for key, item in value.items():
            _storable(key)
            _storable(item)
    elif isinstance(value, list):
        for item in value:
            _storable(item)


class ClientSerializer(serializers.Serializer):
    """A browser tab: it makes its clientId once and keeps it over a reload."""

    clientId = serializers.CharField(min_length=8, max_length=64)


class TurnSerializer(ClientSerializer):
    """`conversation` and `have`: which messages the page holds already, and how many."""

    conversation = serializers.CharField(
        max_length=36, required=False, allow_blank=True, default=""
    )
    have = serializers.IntegerField(min_value=0, required=False, default=0)


class ToolCallSerializer(serializers.Serializer):
    id = serializers.CharField(max_length=200)
    name = serializers.CharField(max_length=100)
    arguments = serializers.DictField()

    def validate_arguments(self, value):
        try:
            _storable(value)
            size = len(json.dumps(value, ensure_ascii=False))
        except RecursionError as exc:
            raise serializers.ValidationError("Nested too deeply.") from exc
        if size > MAX_ARGUMENTS_CHARS:
            raise serializers.ValidationError("Too large.")
        return value


class AssistantMessageSerializer(serializers.Serializer):
    content = serializers.CharField(
        max_length=MAX_ANSWER_CHARS, allow_blank=True, trim_whitespace=False
    )
    toolCalls = serializers.ListField(
        child=ToolCallSerializer(), max_length=MAX_TOOL_CALLS, required=False, default=list
    )

    def validate_content(self, value):
        _storable(value)
        return value


class TokenUsageSerializer(serializers.Serializer):
    inputTokens = serializers.IntegerField(min_value=0, max_value=MAX_TOKEN_COUNT)
    outputTokens = serializers.IntegerField(min_value=0, max_value=MAX_TOKEN_COUNT)
    cachedInputTokens = serializers.IntegerField(
        min_value=0, max_value=MAX_TOKEN_COUNT, required=False, default=0
    )


class ModelResponseSerializer(serializers.Serializer):
    message = AssistantMessageSerializer()
    finishReason = serializers.ChoiceField(choices=["stop", "length", "toolCalls", "contentFilter"])
    model = serializers.CharField(max_length=100, allow_blank=True)
    provider = serializers.CharField(max_length=60)
    usage = TokenUsageSerializer(required=False)


class WalletErrorSerializer(serializers.Serializer):
    code = serializers.RegexField(r"^[a-z0-9_]+$", max_length=60)
    status = serializers.IntegerField(min_value=0, max_value=999, required=False)


class TurnAnswerSerializer(ClientSerializer):
    turn = serializers.UUIDField()
    response = ModelResponseSerializer(required=False)
    error = WalletErrorSerializer(required=False)

    def validate(self, attrs):
        if ("response" in attrs) == ("error" in attrs):
            raise serializers.ValidationError("Send exactly one of response or error.")
        return attrs


# The choice of the lead model, as the widget gets it. It is offered only where
# DEEP_RESEARCH_MODEL_CHOICES lists models; elsewhere none of these keys is there.
#
#   POST capability, POST preferences (answers):
#       "models": ["claude-opus-5-6", "claude-sonnet-5-6"],  # what may be chosen, in this order
#       "model": "claude-opus-5-6"                           # this person's, or the default
#   POST preferences (request): "model": one of "models"; anything else is a 400. It may be
#       sent alone or with "sources"; what is not sent stays as it was.
#   Run object (runs, runs/<id>, answer, start, stop, active):
#       "model": "claude-sonnet-5-6",             # what leads this run: the choice when it was
#                                                 # created, read again when it is started
#       "modelFallbackFrom": "claude-opus-5-6"    # null unless that model was refused
#   report.stats holds "model", and "modelFallbackFrom" after a fallback.
#
#   capability also has "semanticCheck": "ok" | "no_key" | "refused" | "slow" | "failed", in
#   previews and for staff, once a live worker has checked. It is not part of the choice.
class PreferenceSerializer(serializers.Serializer):
    """`sources` or `model` to save them; without, the request only asks what they are."""

    sources = serializers.ListField(
        child=serializers.ChoiceField(choices=SOURCES), required=False, max_length=20
    )

    model = serializers.CharField(max_length=60, required=False)

    def validate_model(self, value):
        if value not in settings.DEEP_RESEARCH_MODEL_CHOICES:
            raise serializers.ValidationError("Not one of the models to choose from.")
        return value

    def validate_sources(self, value):
        if not set(value) & set(SEARCHES):
            raise serializers.ValidationError(f"Keep at least one of {' and '.join(SEARCHES)}.")
        return value


class ActiveSerializer(serializers.Serializer):
    sessionId = serializers.CharField(max_length=100)


def _report(report: dict | None) -> dict | None:
    """The report as the widget gets it: a sheet still being made (sheet.py) is not one."""
    if report and "url" not in report.get("sheet", {"url": ""}):
        return {key: value for key, value in report.items() if key != "sheet"}
    return report


def _wallet_keys(run: ResearchRun) -> dict:
    """What a wallet run has beside the rest: the turn that waits for its page, if one does."""
    waiting = (ResearchRelayTurn.State.OPEN, ResearchRelayTurn.State.CLAIMED)
    turn = run.relay_turns.filter(state__in=waiting).order_by("-seq").values("id", "seq").first()
    return {
        "provider": run.provider,
        "account": run.account,
        "relay": {"turn": str(turn["id"]), "seq": turn["seq"]} if turn else None,
    }


def run_payload(
    run: ResearchRun, owner_ids: list[str], after: int = 0, wallet: bool = False
) -> dict:
    """The run object, with the events after sequence number `after`, and again any earlier
    one that was completed since that one was the newest: the reader replaces it by `seq`.
    `wallet`: the reader may see what only a wallet run has."""
    events = run.events.filter(Q(seq__gt=after) | Q(args__doneSeq__gte=after))
    elapsed = 0
    if run.started_at:
        elapsed = int(((run.finished_at or timezone.now()) - run.started_at).total_seconds())
    on_wallet = run.provider == ResearchRun.WALLET
    return {
        **({} if on_wallet else lead.told(run)),  # the account's model is not ours to name
        **(_wallet_keys(run) if on_wallet and wallet else {}),
        "id": str(run.id),
        "sessionId": run.session_id,
        "messageId": run.message_id,
        "status": run.status,
        "question": run.question,
        "title": run.title,
        "clarification": run.clarification or None,
        "plan": run.plan,
        "planReport": run.plan_report,
        "minutes": limits.minutes_range(run.limit_seconds),
        "sourcesRead": run.sources_read,
        "startedAt": run.started_at.isoformat() if run.started_at else None,
        "elapsedSeconds": elapsed,
        "limitSeconds": run.limit_seconds,
        "stopReason": run.stop_reason or None,
        "events": list(events.values("seq", "type", "args")),
        "report": _report(run.report),
        "reportMessageId": run.report_message_id or None,
        "runsLeft": limits.runs_left(owner_ids),
    }
