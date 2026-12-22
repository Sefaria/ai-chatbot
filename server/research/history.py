"""
What chat's history and conversation views need to know about research.

With the flag off nothing is added and nothing is queried. Deleting is not behind the flag:
what was kept while it was on goes with its conversation.
"""

from django.conf import settings

from chat.models import ChatMessage

from . import states
from .models import ResearchRun


def _runs(owner_ids: list[str], session_ids: list[str]):
    """The owner's runs in these conversations, oldest first; deleted ones are left out."""
    return (
        ResearchRun.objects.filter(session_id__in=session_ids, user_id__in=owner_ids)
        .exclude(question="")
        .order_by("created_at")
    )


def mark_messages(messages: list[dict], session_id: str, owner_ids: list[str]) -> list[dict]:
    """Add `researchRunId` to a run's question and to the answer saved for it."""
    if settings.DEEP_RESEARCH_MODE == "off":
        return messages
    asked = _runs(owner_ids, [session_id]).values_list("question_message_id", "id")
    runs = {message_id: str(run_id) for message_id, run_id in asked}
    if not runs:
        return messages
    answers = ChatMessage.objects.filter(
        session_id=session_id, message_id__in=list(runs), response_message__isnull=False
    ).values_list("message_id", "response_message__message_id")
    runs.update({answer: runs[question] for question, answer in answers})
    for message in messages:
        if run_id := runs.get(message["messageId"]):
            message["researchRunId"] = run_id
    return messages


def mark_conversations(conversations: list[dict], owner_ids: list[str]) -> list[dict]:
    """Add `researchStatus`, the status of the latest run, to each list row that has one."""
    if settings.DEEP_RESEARCH_MODE == "off":
        return conversations
    ids = [conversation["sessionId"] for conversation in conversations]
    latest = dict(_runs(owner_ids, ids).values_list("session_id", "status"))
    for conversation in conversations:
        if status := latest.get(conversation["sessionId"]):
            conversation["researchStatus"] = status
    return conversations


def discard_session(session_id: str) -> None:
    """The conversation is being deleted."""
    runs = ResearchRun.objects.filter(session_id=session_id)
    for run_id in list(runs.values_list("id", flat=True)):
        states.discard(run_id)
