"""
A record of each run, to analyse what was asked, what came of it and how.

Sent to the Braintrust project DEEP_RESEARCH_BRAINTRUST_PROJECT, one trace a run, only for
runs created while it was named (run.trace). Under its root span is a child span for each
turn, tool call, compaction and model loop (trace.py). Empty, the default, sends nothing: research text
otherwise goes to no trace. The worker sends it after the run has ended, however it ended, and
again when something more is known. export_research_runs writes the same records from the database.
"""

import hashlib
import json
import logging
import os

import httpx
from django.conf import settings
from django.db.models import Q, Value
from django.db.models.functions import Greatest

from chat.models import ChatMessage

from .models import ResearchRun

logger = logging.getLogger("chat.research")

API = "https://api.braintrust.dev/v1"
SEND_SECONDS = 10  # of each request
BATCH = 20  # runs a sweep
BATCH_BYTES = 3_000_000  # of spans in one request; the API takes 6 MB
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


def _span_id(run_id, seq: int) -> str:
    return f"{run_id}-{seq}"


def _metrics(tokens: dict, cost: float | None) -> dict:
    """Braintrust's names; prompt_tokens includes what was read from and written to cache."""
    prompt = sum(tokens.get(k, 0) for k in ("input", "cache_read", "cache_write"))
    return {
        "prompt_tokens": prompt,
        "completion_tokens": tokens.get("output", 0),
        "prompt_cached_tokens": tokens.get("cache_read", 0),
        "prompt_cache_creation_tokens": tokens.get("cache_write", 0),
        **({} if cost is None else {"estimated_cost": cost}),
    }


def _children(run: ResearchRun) -> list[dict]:
    """A child span for each trace row; a tool's is under the turn that asked for it."""
    rows = list(run.trace_rows.order_by("started_at", "seq"))
    asked = [  # (stage, tool, input, the turn's span), each claimed by one call
        (row.stage, tool["name"], tool["input_hash"], _span_id(run.pk, row.seq))
        for row in rows
        if row.kind == "turn"
        for tool in row.data.get("tools", [])
    ]
    spans = []
    for row in rows:
        data = dict(row.data)
        span_id, parent = _span_id(run.pk, row.seq), str(run.pk)
        said = {}
        if row.kind == "turn":
            said["output"] = {k: data.pop(k, None) for k in ("text", "thinking", "tools")}
        elif row.kind == "tool":
            key = (row.stage, row.name, input_hash(data.get("input")))
            found = next((i for i, call in enumerate(asked) if call[:3] == key), None)
            if found is not None:
                parent = asked.pop(found)[3]
            said = {"input": data.pop("input", None), "output": data.pop("output", None)}
        model_call = row.kind in ("turn", "compaction")
        cost = None if row.cost_usd is None else float(row.cost_usd)
        kind = "llm" if model_call else "tool" if row.kind == "tool" else "task"
        spans.append(
            {
                "id": span_id,  # from the run and seq, so that sending again replaces
                "span_id": span_id,
                "root_span_id": str(run.pk),
                "span_parents": [parent],
                "span_attributes": {
                    "name": row.name if row.kind == "tool" else row.kind,
                    "type": kind,
                },
                "created": row.started_at.isoformat(),
                **said,
                "metadata": {
                    **data,
                    **{k: v for k, v in row.tokens.items() if k.startswith("cache_write_")},
                    "seq": row.seq,
                    "stage": row.stage,
                    "attempt": row.attempt,
                },
                "metrics": {
                    "start": row.started_at.timestamp(),
                    "end": row.ended_at.timestamp(),
                    **(_metrics(row.tokens, cost) if model_call else {}),
                },
            }
        )
    return spans


def _events(run: ResearchRun) -> list[dict]:
    """The root span and its children. Braintrust adds up the tokens and cost of every span
    of a trace, so the root's metrics are only what no child has: without children, all."""
    data = record(run)
    tokens, cost = data["tokens"], data["cost_usd"]
    children = _children(run)
    started = run.started_at or run.created_at
    ids = dict.fromkeys(("id", "span_id", "root_span_id"), data["run_id"])
    left = _metrics(tokens, cost)
    for name in left:
        theirs = sum(span["metrics"].get(name, 0) for span in children)
        left[name] = max(left[name] - theirs, 0)
    root = {
        **ids,  # the same ids every time, so that sending again replaces
        "span_attributes": {"name": "deep-research", "type": "task"},
        "created": data["created"],
        "input": data.pop("question"),
        "output": data.pop("report"),
        "metadata": data,
        "metrics": {
            "start": started.timestamp(),
            "end": (run.finished_at or run.updated_at).timestamp(),
            **left,
        },
    }
    return [root, *children]


def _gone(run: ResearchRun) -> list[dict]:
    """Take back the root and every child there may be, rows or no rows."""
    ids = [str(run.id), *(_span_id(run.id, n) for n in range(1, run.trace_seq + 1))]
    return [{"id": one, "_object_delete": True} for one in ids]


def _batches(events: list[dict]):
    """In requests under BATCH_BYTES; a span larger than that goes alone."""
    batch, size = [], 0
    for event in events:
        more = len(json.dumps(event))  # ASCII, as long as anything sent for it
        if batch and size + more > BATCH_BYTES:
            yield batch
            batch, size = [], 0
        batch.append(event)
        size += more
    yield batch


def _take_back_if_deleted(run: ResearchRun, sent: list[dict]) -> None:
    """A conversation deleted while its spans were on their way may already have been taken
    back, by another worker: they are then to be taken back again, every one that was sent."""
    seq = max(event["metadata"].get("seq", 0) for event in sent)
    ResearchRun.objects.filter(pk=run.pk, question="").update(
        trace=DELETE, trace_seq=Greatest("trace_seq", Value(seq))
    )


def sweep() -> None:
    """Send what has ended and is not sent. A failure is logged and tried again next time."""
    if not on():
        return
    due = ResearchRun.objects.filter(
        # An emptied run with rows: deleted by code that knows of no rows (a shared database)
        Q(trace__in=(PENDING, SENDING, DELETE)) | Q(question="", trace_seq__gt=0)
    ).exclude(status__in=ResearchRun.UNFINISHED)
    runs = list(due.order_by("finished_at")[:BATCH])
    if not runs:
        return
    headers = {"Authorization": f"Bearer {os.environ['BRAINTRUST_API_KEY']}"}
    with httpx.Client(headers=headers, timeout=SEND_SECONDS, transport=TRANSPORT) as client:

        def post(path: str, body: dict) -> dict:
            return client.post(f"{API}/{path}", json=body).raise_for_status().json()

        project = None
        for run in runs:
            if not run.question and run.trace != DELETE:
                ResearchRun.objects.filter(pk=run.pk, question="").update(trace=DELETE)
                run.trace = DELETE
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
                events = _gone(run) if run.trace == DELETE else _events(run)
                for batch in _batches(events):
                    # Deleted or changed meanwhile: the rest is not sent
                    still = ResearchRun.objects.filter(pk=run.pk, trace=run.trace)
                    if not still.exists():
                        break
                    try:
                        post(f"project_logs/{project}/insert", {"events": batch})
                    finally:  # one that failed may have arrived all the same
                        if run.trace != DELETE:
                            _take_back_if_deleted(run, events)
            except Exception as exc:
                # The type and status only: an answer may repeat what was sent.
                status = getattr(getattr(exc, "response", None), "status_code", "")
                logger.warning(
                    "research run=%s record error=%s %s", run.id, type(exc).__name__, status
                )
                unsent = ResearchRun.objects.filter(pk=run.pk, trace=SENDING)
                unsent.update(trace=PENDING)
                continue
            done = {"trace": SENT}
            if run.trace == DELETE:
                done = {"trace": "", "trace_seq": 0}
                run.trace_rows.all().delete()
            ResearchRun.objects.filter(pk=run.pk, trace=run.trace).update(**done)
