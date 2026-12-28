"""Request bodies of the research API, and the one shape every run answer has."""

from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers

from . import lead, limits
from .models import ResearchRun
from .sources import SEARCHES, SOURCES

MAX_QUESTION_CHARS = 4000
# A plan line is a step: its title, then a "- " line for each question under it.
MAX_PLAN_LINES = 8
MAX_PLAN_LINE_CHARS = 760
MAX_PLAN_REPORT_CHARS = 600
MAX_RUN_TITLE_CHARS = 80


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


def run_payload(run: ResearchRun, owner_ids: list[str], after: int = 0) -> dict:
    """The run object, with the events after sequence number `after`, and again any earlier
    one that was completed since that one was the newest: the reader replaces it by `seq`."""
    events = run.events.filter(Q(seq__gt=after) | Q(args__doneSeq__gte=after))
    elapsed = 0
    if run.started_at:
        elapsed = int(((run.finished_at or timezone.now()) - run.started_at).total_seconds())
    return {
        **lead.told(run),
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
