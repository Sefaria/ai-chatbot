"""
A record of each run, to analyse what was asked and what came of it.

Sent to the Braintrust project DEEP_RESEARCH_BRAINTRUST_PROJECT, one trace a run, only for
runs created while it was named (run.trace). Empty, the default, sends nothing: research text
otherwise goes to no trace. The worker sends it after the run has ended, however it ended, and
again when something more is known. export_research_runs writes the same records from the database.
"""

import hashlib
import json
import logging
import os

import httpx
from django.conf import settings

from chat.models import ChatMessage

from .models import ResearchRun

logger = logging.getLogger("chat.research")

API = "https://api.braintrust.dev/v1"
SEND_SECONDS = 10  # of each request
BATCH = 20  # runs a sweep
TRANSPORT = None  # the tests' fake

# run.trace: "" not recorded; then
PENDING, SENDING, SENT, DELETE = "pending", "sending", "sent", "delete"


def on() -> bool:
    return bool(
        settings.DEEP_RESEARCH_BRAINTRUST_PROJECT
        and settings.BRAINTRUST_LOGGING_ENABLED
        and os.environ.get("BRAINTRUST_API_KEY")
    )


def mark_for_new_run() -> str:
    return PENDING if on() else ""


def changed(runs) -> None:
    """Something more is known of these runs: send once more those sent, or being sent."""
    if on():
        runs.filter(trace__in=(SENDING, SENT)).update(trace=PENDING)


def record(run: ResearchRun) -> dict:
    """Everything kept of a run for analysis. Passages by ref only, never their text."""
    report = dict(run.report or {})
    sheet = "url" in (report.pop("sheet", None) or {})
    follow_up = (
        bool(run.finished_at)
        and ChatMessage.objects.filter(
            session_id=run.session_id,
            role=ChatMessage.Role.USER,
            server_timestamp__gt=run.finished_at,
        ).exists()
    )
    seconds = None
    if run.started_at and run.finished_at:
        seconds = round((run.finished_at - run.started_at).total_seconds())
    return {
        "run_id": str(run.id),
        "user": run.user_id,  # as chat stores it and its traces name it, never Sefaria's id
        "created": run.created_at.isoformat(),
        "finished": run.finished_at.isoformat() if run.finished_at else None,
        "status": run.status,
        "stop_reason": run.stop_reason,
        "language": run.language,
        "question": run.question,
        "clarification": run.clarification,
        "answer": run.answer,
        "plan_proposed": run.plan_proposed,
        "plan": run.plan,
        "plan_report": run.plan_report,
        "title": run.title,
        "model": run.model or settings.DEEP_RESEARCH_MODEL,
        "model_fallback_from": run.model_fallback_from,
        "sources": run.search_sources,
        "app_version": run.app_version,
        "steps": list(run.events.values("seq", "type", "args")),
        "passages": list(dict.fromkeys(run.sources.order_by("id").values_list("ref", flat=True))),
        "checks": run.checks,
        "report": report or None,
        "cost_usd": float(run.cost_usd),
        "tokens": run.usage,
        "tool_calls": run.tool_calls,
        "seconds": seconds,
        "follow_up": follow_up,
        "sheet": sheet,
    }


def input_hash(data) -> str:
    """To match a tool call with the turn that asked for it."""
    text = json.dumps(data, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _event(run: ResearchRun) -> dict:
    data = record(run)
    tokens = data.pop("tokens")
    prompt = sum(tokens.get(k, 0) for k in ("input", "cache_read", "cache_write"))
    started = run.started_at or run.created_at
    ids = dict.fromkeys(("id", "span_id", "root_span_id"), data["run_id"])
    return {
        **ids,  # the same ids every time, so that sending again replaces
        "span_attributes": {"name": "deep-research", "type": "task"},
        "created": data["created"],
        "input": data.pop("question"),
        "output": data.pop("report"),
        "metadata": data,
        "metrics": {
            "start": started.timestamp(),
            "end": (run.finished_at or run.updated_at).timestamp(),
            "prompt_tokens": prompt,
            "completion_tokens": tokens.get("output", 0),
            "prompt_cached_tokens": tokens.get("cache_read", 0),
            "prompt_cache_creation_tokens": tokens.get("cache_write", 0),
            "estimated_cost": data["cost_usd"],
        },
    }


def sweep() -> None:
    """Send what has ended and is not sent. A failure is logged and tried again next time."""
    if not on():
        return
    due = ResearchRun.objects.filter(trace__in=(PENDING, SENDING, DELETE)).exclude(
        status__in=ResearchRun.UNFINISHED
    )
    runs = list(due.order_by("finished_at")[:BATCH])
    if not runs:
        return
    headers = {"Authorization": f"Bearer {os.environ['BRAINTRUST_API_KEY']}"}
    with httpx.Client(headers=headers, timeout=SEND_SECONDS, transport=TRANSPORT) as client:

        def post(path: str, body: dict) -> dict:
            return client.post(f"{API}/{path}", json=body).raise_for_status().json()

        project = None
        for run in runs:
            if run.trace != DELETE:
                # Marked before it is read, so that what is learned from here on is seen:
                # changed() takes the mark back, and the run stays to be sent again
                row = ResearchRun.objects.filter(pk=run.pk, trace=run.trace)
                if not row.update(trace=SENDING):
                    continue
                run.refresh_from_db()
                run.trace = SENDING
            try:
                name = {"name": settings.DEEP_RESEARCH_BRAINTRUST_PROJECT}
                project = project or post("project", name)["id"]
                gone = {"id": str(run.id), "_object_delete": True}
                event = gone if run.trace == DELETE else _event(run)
                post(f"project_logs/{project}/insert", {"events": [event]})
            except Exception as exc:
                # The type and status only: an answer may repeat what was sent.
                status = getattr(getattr(exc, "response", None), "status_code", "")
                logger.warning(
                    "research run=%s record error=%s %s", run.id, type(exc).__name__, status
                )
                unsent = ResearchRun.objects.filter(pk=run.pk, trace=SENDING)
                unsent.update(trace=PENDING)
                continue
            done = "" if run.trace == DELETE else SENT
            ResearchRun.objects.filter(pk=run.pk, trace=run.trace).update(trace=done)
