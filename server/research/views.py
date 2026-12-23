"""
/api/v2/research/: every endpoint is a POST with the user token in the body, like chat.

The run endpoints only record what the person asked for; the worker does the research.
"""

import functools
import logging
import re
import uuid
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from rest_framework.decorators import api_view
from rest_framework.response import Response

from chat.models import ChatMessage, ChatSession
from chat.serializers import IdentitySerializerMixin
from chat.V2.agent.sefaria_client import _get_default_sefaria_base_url
from chat.V2.services import create_or_get_session, save_user_message
from chat.V2.services.session_service import SessionOwnershipError
from chat.V2.views import _authenticate_actor_or_response

from . import lead, limits, planner, record, sheet, sources, states
from .access import research_allowed
from .models import ResearchRun
from .serializers import (
    ActiveSerializer,
    AnswerSerializer,
    CreateRunSerializer,
    PreferenceSerializer,
    RunStatusSerializer,
    StartSerializer,
    run_payload,
)

logger = logging.getLogger("chat.research")

ERROR_STATUS = {
    "research_unavailable": 404,
    "not_found": 404,
    "wrong_state": 409,
    "already_researched": 409,
    "not_allowed_question": 422,
    "daily_limit": 429,
    "busy": 429,
    "sheet_failed": 502,
    "sheet_pending": 409,
}


class AlreadyResearched(Exception):
    """The conversation already holds a research with its full report: one to a chat."""


class NotFound(Exception):
    """Unknown, or someone else's: the answer must not tell which."""


def _error(code: str) -> Response:
    return Response({"error": code}, status=ERROR_STATUS[code])


def _invalid(serializer) -> Response:
    return Response({"error": "Invalid request", "details": serializer.errors}, status=400)


def research_endpoint(body_serializer=None):
    """A POST endpoint for an allowed user: handler(actor, data, **url_args) -> Response.

    Anyone else gets the same 404, whatever the rest of the body holds.
    """

    def decorator(handler):
        @functools.wraps(handler)
        def view(request, **url_args):
            if settings.DEEP_RESEARCH_MODE == "off":
                return _error("research_unavailable")
            identity = IdentitySerializerMixin(data=request.data)
            if not identity.is_valid():
                return _invalid(identity)
            actor = _authenticate_actor_or_response(request, identity.validated_data)
            if isinstance(actor, Response):
                return actor
            if not research_allowed(actor):
                return _error("research_unavailable")

            data = {}
            if body_serializer:
                body = body_serializer(data=request.data)
                if not body.is_valid():
                    return _invalid(body)
                data = body.validated_data
            try:
                return handler(actor, data, **url_args)
            except NotFound:
                return _error("not_found")
            except states.WrongState:
                return _error("wrong_state")
            except AlreadyResearched:
                return _error("already_researched")
            except sheet.SheetFailed:
                return _error("sheet_failed")
            except sheet.SheetPending:
                return _error("sheet_pending")
            except limits.LimitReached as exc:
                return _error(exc.code)
            except planner.Refused as exc:
                body = {"error": "not_allowed_question", "message": exc.message}
                return Response(body, status=ERROR_STATUS["not_allowed_question"])

        return api_view(["POST"])(view)

    return decorator


def _own_run(actor, run_id: str) -> ResearchRun:
    try:
        pk = uuid.UUID(run_id)
    except ValueError as exc:
        raise NotFound from exc
    runs = ResearchRun.objects.filter(pk=pk, user_id__in=actor.user_id_candidates)
    run = runs.exclude(question="").first()  # empty: deleted with its conversation
    if not run:
        raise NotFound
    return run


def _run_response(actor, run: ResearchRun, after: int = 0, status: int = 200) -> Response:
    return Response(run_payload(run, actor.user_id_candidates, after), status=status)


def _question_language(text: str) -> str:
    """The report follows the question's language: Hebrew or English."""
    hebrew = len(re.findall("[א-ת]", text))
    return "he" if hebrew > len(re.findall("[A-Za-z]", text)) else "en"


@research_endpoint()
def capability(actor, data):
    staff = actor.sefaria_user_id in settings.DEEP_RESEARCH_STAFF_USER_IDS
    shown = settings.DEEP_RESEARCH_SHOW_CHECKS or staff
    check = limits.meaning_check() if shown else ""
    return Response(
        {
            **({"semanticCheck": check} if check else {}),
            "enabled": True,
            "available": limits.worker_available(),
            "runs_left": limits.runs_left(actor.user_id_candidates),
            "runs_total": settings.DEEP_RESEARCH_RUNS_PER_USER_PER_DAY,
            "minutes": limits.minutes_range(settings.DEEP_RESEARCH_MAX_SECONDS),
            "sources": sources.as_flags(sources.preference(actor.user_id_candidates)),
            **lead.as_choice(actor.user_id_candidates),
        }
    )


@research_endpoint(PreferenceSerializer)
def preferences(actor, data):
    """What the person's research searches with and, where there is a choice, which model
    leads it; either is saved first when it was sent."""
    if "sources" in data:
        sources.save_preference(actor.user_id, data["sources"])
    if "model" in data:
        lead.save_preference(actor.user_id, data["model"])
    chosen = sources.preference(actor.user_id_candidates)
    body = {"sources": sources.as_flags(chosen), **lead.as_choice(actor.user_id_candidates)}
    return Response(body)


def _check_new_run(actor, data) -> None:
    """Everything that refuses a new run: asked before the guardrail call is paid for, and
    again under the lock, where the answer counts."""
    owner_ids = actor.user_id_candidates
    session = ChatSession.objects.filter(session_id=data["sessionId"]).first()
    if session and session.user_id not in owner_ids:
        raise NotFound
    mine = {"message_id": data["messageId"], "user_id__in": owner_ids}
    if (
        ResearchRun.objects.filter(
            session_id=data["sessionId"], status__in=ResearchRun.UNFINISHED
        ).exists()
        or ChatMessage.objects.filter(**mine).exists()
        or ResearchRun.objects.filter(**mine).exists()
    ):
        raise states.WrongState
    # Only a full report closes the conversation to research: any other end may be tried again
    done = ResearchRun.Status.DONE
    # Not one of a deleted conversation: it is emptied, but keeps its status (history._runs)
    runs = ResearchRun.objects.filter(session_id=data["sessionId"], status=done)
    if runs.exclude(question="").exists():
        raise AlreadyResearched
    limits.check_user_limit(owner_ids)
    limits.check_capacity(settings.DEEP_RESEARCH_MAX_COST_USD)


def _save_question(session: ChatSession, actor, data) -> str:
    """Save the question as a chat message and return the id it was saved under.

    Message ids are unique over all conversations, and only the person's own are looked at.
    An id that is taken all the same gets a fresh one here, and the request is answered as
    for any new id.
    """
    fields = {
        "session": session,
        "actor": actor,
        "turn_id": ChatMessage.generate_turn_id(),
        "content": data["text"],
        "locale": data["locale"],
    }
    try:
        with transaction.atomic():
            return save_user_message(message_id=data["messageId"], **fields).message_id
    except IntegrityError:
        return save_user_message(message_id=ChatMessage.generate_message_id(), **fields).message_id


def _keep_cost(actor, cost: Decimal) -> None:
    """A paid check whose run was then refused. There is no run to charge, so a closed, empty
    one keeps the cost in the day's total. It does not count as one of the person's runs."""
    ResearchRun.objects.create(
        user_id=actor.user_id,
        status=ResearchRun.Status.FAILED,
        limit_seconds=0,
        limit_tool_calls=0,
        limit_cost_usd=0,
        cost_usd=cost,
        finished_at=timezone.now(),
    )


@research_endpoint(CreateRunSerializer)
def create_run(actor, data):
    _check_new_run(actor, data)
    cost = planner.guard(data["text"])
    try:
        with transaction.atomic():
            limits.lock()
            _check_new_run(actor, data)
            try:
                session, _ = create_or_get_session(data["sessionId"], actor)
            except SessionOwnershipError as exc:
                raise NotFound from exc
            run = ResearchRun.objects.create(
                user_id=actor.user_id,
                session_id=session.session_id,
                message_id=data["messageId"],
                question_message_id=_save_question(session, actor, data),
                question=data["text"],
                language=_question_language(data["text"]),
                model=lead.preference(actor.user_id_candidates),
                app_version=settings.APP_COMMIT[:60],
                trace=record.mark_for_new_run(),
                locale=data["locale"],
                sefaria_base_url=_get_default_sefaria_base_url(),
                limit_seconds=settings.DEEP_RESEARCH_MAX_SECONDS,
                limit_tool_calls=settings.DEEP_RESEARCH_MAX_TOOL_CALLS,
                limit_cost_usd=settings.DEEP_RESEARCH_MAX_COST_USD,
                cost_usd=cost,
            )
    except (NotFound, states.WrongState, limits.LimitReached):
        _keep_cost(actor, cost)  # outside the transaction that was rolled back
        raise
    logger.info("research run=%s created", run.id)
    return _run_response(actor, run, status=201)


@research_endpoint(RunStatusSerializer)
def run_status(actor, data, run_id):
    return _run_response(actor, _own_run(actor, run_id), after=data["after"])


def _reactivate(run: ResearchRun, to: str, **fields) -> ResearchRun:
    """Hand a run that was waiting for the person back to the worker, if there is room."""
    with transaction.atomic():
        limits.lock()
        run = states.move(run.id, to, **fields)
        # Raising here rolls the move back.
        limits.check_capacity(run.limit_cost_usd, run_id=run.id)
    return run


def _guard(run: ResearchRun, text: str, context: str) -> None:
    """The guardrail on a run's own text, charged to the run whatever happens next."""
    # Not worth paying for when there is no room; _reactivate asks again under the lock
    limits.check_capacity(run.limit_cost_usd, run_id=run.id)
    try:
        cost = planner.guard(text, context=context)
    except planner.Refused as exc:
        _charge(run, exc.cost)
        raise
    _charge(run, cost)


def _charge(run: ResearchRun, cost: Decimal) -> None:
    ResearchRun.objects.filter(pk=run.pk).update(cost_usd=F("cost_usd") + cost)


@research_endpoint(AnswerSerializer)
def answer(actor, data, run_id):
    run = _own_run(actor, run_id)
    if run.status != ResearchRun.Status.NEEDS_ANSWER:
        raise states.WrongState
    text = data.get("text", "")
    if text:
        asked = f"Research question: {run.question}\nClarifying question: {run.clarification}"
        _guard(run, text, asked)
    run = _reactivate(run, ResearchRun.Status.PLANNING, answer=text)
    return _run_response(actor, run)


@research_endpoint(StartSerializer)
def start(actor, data, run_id):
    run = _own_run(actor, run_id)
    if run.status != ResearchRun.Status.PLAN_READY:
        raise states.WrongState
    # What was edited is the person's own text
    edited = data["plan"] if "plan" in data and data["plan"] != run.plan else []
    if data.get("plan_report") and data["plan_report"] != run.plan_report:
        edited = [*edited, data["plan_report"]]
    if edited:
        context = f"Research question: {run.question}\nThe person edited the research plan."
        _guard(run, "\n".join(edited), context)
    with transaction.atomic():  # the choice as it is at the start, for the whole research
        chosen = list(sources.preference(actor.user_id_candidates))
        model = lead.at_start(run, actor.user_id_candidates)
        fields = {"search_sources": chosen, **model, **data}
        run = _reactivate(run, ResearchRun.Status.QUEUED, **fields)
    return _run_response(actor, run)


@research_endpoint()
def source_sheet(actor, data, run_id):
    run = _own_run(actor, run_id)
    made = sheet.make_sheet(run.id, actor)
    record.changed(ResearchRun.objects.filter(pk=run.pk))
    return Response({"url": made["url"], "skipped": made["skipped"]})


@research_endpoint()
def stop(actor, data, run_id):
    return _run_response(actor, states.stop(_own_run(actor, run_id).id))


@research_endpoint(ActiveSerializer)
def active(actor, data):
    session = ChatSession.objects.filter(session_id=data["sessionId"]).first()
    if session and session.user_id not in actor.user_id_candidates:
        raise NotFound
    run = ResearchRun.objects.filter(
        session_id=data["sessionId"],
        user_id__in=actor.user_id_candidates,
        status__in=ResearchRun.UNFINISHED,
    ).first()
    return Response({"run": run_payload(run, actor.user_id_candidates) if run else None})
