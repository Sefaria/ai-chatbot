"""
V2 streaming chat endpoint — the primary API used by the Svelte frontend.

Request flow:
    POST /api/v2/chat/stream
    → authenticate via userId token
    → create/resume session, load conversation summary
    → save user message to DB
    → return SSE StreamingHttpResponse that:
        1. Runs the agent on a background thread
        2. Streams progress events (tool_start, tool_end, status) in real-time
        3. On success: updates summary, persists response, yields final "message" event
        4. On error: persists error message, yields "error" event
        5. On cancel: abandons the turn, persists no answer, yields "cancelled" event

Also includes:
    POST /api/v2/chat/cancel      — abandons an in-flight turn (see chat_cancel_v2)
    GET  /api/v2/prompts/defaults — returns default Braintrust prompt slugs
    POST /api/v2/chat/feedback    — logs user feedback to Braintrust
"""

import asyncio
import concurrent.futures
import contextvars
import json
import logging
import queue
import threading
import time
from decimal import Decimal
from urllib.parse import urlsplit

import braintrust
from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.http import StreamingHttpResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from research.history import report_context

from .. import anon_access
from ..auth import (
    AuthenticationRequired,
    InvalidUserToken,
    UserTokenExpired,
    anonymous_user_id,
    authenticate_request,
)
from ..models import ChatMessage, ChatSession
from ..serializers import (
    AnonClaimRequestSerializer,
    CancelRequestSerializer,
    ChatRequestSerializer,
    ClientStreamEventSerializer,
    FeedbackRequestSerializer,
    RecoveryRequestSerializer,
)
from .agent import (
    AgentProgressUpdate,
    ConversationMessage,
    MessageContext,
    TurnCancelled,
    get_agent_service,
)
from .agent.tracing_guard import suppress_tracing
from .logging import get_turn_logging_service
from .origin import resolve_origin
from .personalization import gate as personalization_gate
from .personalization import plain_shadow
from .personalization import runtime as personalization_runtime
from .pricing import bind_cost_accumulator, init_cost_accumulator, reset_cost_accumulator
from .prompts.prompt_fragments import ERROR_FALLBACK_MESSAGE, INTERNAL_ERROR_MESSAGE
from .services import (
    create_or_get_session,
    load_session_summary,
    save_user_message,
)
from .summarization import get_summary_service
from .utils import flush_braintrust as _flush_braintrust
from .utils import get_braintrust_config

logger = logging.getLogger("chat")

STREAM_KEEPALIVE_INTERVAL_SECONDS = 60
# The SSE loop wakes on this cadence even when the agent is quiet, so the
# shared cancel flag is noticed promptly. Keepalive comments are still only
# emitted every STREAM_KEEPALIVE_INTERVAL_SECONDS of silence.
STREAM_CANCEL_POLL_SECONDS = 0.25
STREAM_HEARTBEAT_TIMEOUT_MS = 90_000
STREAM_PROGRESS_QUEUE_MAXSIZE = 100
CLIENT_STREAM_EVENT_RATE_LIMIT = 30
CLIENT_STREAM_EVENT_WINDOW_SECONDS = 60


def build_session_info(session) -> dict:
    """Build session info dict for API response."""
    return {
        "turnCount": session.turn_count or 0,
    }


def _compute_turn_count(session_id: str) -> int:
    """Count completed turns directly from message linkage."""
    return ChatMessage.objects.filter(
        session_id=session_id,
        role=ChatMessage.Role.USER,
        response_message__isnull=False,
        response_message__status=ChatMessage.Status.SUCCESS,
    ).count()


def _mark_turn_started(user_message_id: int) -> None:
    now = timezone.now()
    ChatMessage.objects.filter(id=user_message_id).update(
        processing_state=ChatMessage.ProcessingState.STARTED,
        processing_started_at=now,
        processing_heartbeat_at=now,
        processing_finished_at=None,
        processing_error="",
    )


def _mark_turn_running(user_message_id: int) -> None:
    ChatMessage.objects.filter(
        id=user_message_id, processing_state=ChatMessage.ProcessingState.STARTED
    ).update(
        processing_state=ChatMessage.ProcessingState.RUNNING,
        processing_heartbeat_at=timezone.now(),
        processing_error="",
    )


def _mark_turn_heartbeat(user_message_id: int) -> None:
    ChatMessage.objects.filter(
        id=user_message_id,
        processing_state__in=[
            ChatMessage.ProcessingState.STARTED,
            ChatMessage.ProcessingState.RUNNING,
            ChatMessage.ProcessingState.CANCELLING,
        ],
    ).update(
        processing_heartbeat_at=timezone.now(),
    )


def _mark_turn_completed(user_message_id: int) -> None:
    now = timezone.now()
    ChatMessage.objects.filter(id=user_message_id).update(
        processing_state=ChatMessage.ProcessingState.COMPLETED,
        processing_heartbeat_at=now,
        processing_finished_at=now,
        processing_error="",
    )


def _mark_turn_failed(user_message_id: int, error: str = "") -> None:
    now = timezone.now()
    ChatMessage.objects.filter(id=user_message_id).update(
        processing_state=ChatMessage.ProcessingState.FAILED,
        processing_heartbeat_at=now,
        processing_finished_at=now,
        processing_error=error or "",
    )


def _mark_turn_cancelled(user_message_id: int) -> int:
    """Fence the turn against future publication; worker cleanup may continue."""
    now = timezone.now()
    return ChatMessage.objects.filter(
        id=user_message_id,
        processing_state__in=[
            ChatMessage.ProcessingState.STARTED,
            ChatMessage.ProcessingState.RUNNING,
            ChatMessage.ProcessingState.CANCELLING,
        ],
    ).update(
        processing_state=ChatMessage.ProcessingState.CANCELLED,
        processing_heartbeat_at=now,
        processing_finished_at=now,
        processing_error="",
    )


def _is_turn_cancelled(user_message_id: int) -> bool:
    """Read the durable cross-process stop fence (including legacy requests)."""
    return ChatMessage.objects.filter(
        id=user_message_id,
        processing_state__in=[
            ChatMessage.ProcessingState.CANCELLING,
            ChatMessage.ProcessingState.CANCELLED,
        ],
    ).exists()


def _build_recovery_status_payload(user_message: ChatMessage) -> dict:
    heartbeat_at = user_message.processing_heartbeat_at or user_message.processing_started_at
    payload = {
        "requestFound": True,
        "processingState": user_message.processing_state or "",
        "heartbeatTimeoutMs": STREAM_HEARTBEAT_TIMEOUT_MS,
    }
    if heartbeat_at is not None:
        heartbeat_age_ms = max(int((timezone.now() - heartbeat_at).total_seconds() * 1000), 0)
        payload["lastHeartbeatAt"] = heartbeat_at.isoformat()
        payload["heartbeatAgeMs"] = heartbeat_age_ms
        payload["status"] = (
            "stale" if heartbeat_age_ms >= STREAM_HEARTBEAT_TIMEOUT_MS else "running"
        )
        return payload

    payload["status"] = "pending"
    return payload


def _narration_messages_payload(messages) -> list[dict]:
    """Narration rows in display order, for the live turn to show alongside
    the final answer -- the same rows a history reload would show."""
    return [
        {
            "messageId": message.message_id,
            "timestamp": message.server_timestamp.isoformat(),
            "content": message.content,
        }
        for message in messages
    ]


def _build_response_payload(
    *,
    response_message: ChatMessage,
    session_id: str,
    turn_count: int,
    stats: dict,
    trace_id: str | None = None,
    recovered: bool = False,
    narration_messages: list | None = None,
    personalization_notice: bool = False,
) -> dict:
    payload = {
        "messageId": response_message.message_id,
        "sessionId": session_id,
        "timestamp": response_message.server_timestamp.isoformat(),
        "markdown": response_message.content,
        "traceId": trace_id,
        "toolCalls": response_message.tool_calls_data or [],
        "session": {"turnCount": turn_count},
        "stats": stats,
        "recovered": recovered,
        "status": response_message.status,
        "narrationMessages": _narration_messages_payload(narration_messages or []),
    }
    if personalization_notice:
        payload["personalizationNotice"] = True
    return payload


def _personalization_record(*, notice: bool) -> dict | None:
    """What the assistant message keeps of the turn's personalization, so history and recover show
    it again: the notice flag, only when the turn showed it."""
    record = {}
    if notice:
        record["notice"] = True
    return record or None


def _anon_payload_fields(actor) -> dict:
    """For a logged-out visitor under a limit: how many free answers are left. At the
    limit, also how many questions they sent (for analytics; only then, so other
    answers don't pay for the query)."""
    if not actor.is_anonymous:
        return {}
    remaining = anon_access.anon_answers_remaining(actor.user_id)
    if remaining is None:
        return {}
    fields = {"anonResponsesRemaining": remaining}
    if remaining == 0:
        fields["anonMessagesSent"] = anon_access.count_anon_messages(actor.user_id)
    return fields


def _build_appetizer_payload(result) -> dict:
    return {
        "version": 1,
        "topics": [
            {
                "topicSlug": topic.topic_slug,
                "topicTitle": topic.topic_title,
                "topicUrl": topic.topic_url,
            }
            for topic in result.topics
        ],
        "servedAt": timezone.now().isoformat(),
    }


def _queue_personalization_job(
    actor,
    user_id: str,
    *,
    plain: bool,
    response_message,
    trace_id: str | None = None,
) -> None:
    """After a saved, successful reply on a personalized-eligible turn, queue the `every_message`
    Profile job when `PERSONALIZATION_EVERY_MESSAGE` is on (any environment) or the user's testing
    switch is on (a tester's own choice, lab only). Otherwise the nightly update and Run Now build
    the Profile. Never raises and never waits."""
    try:
        if (
            plain
            or actor.is_anonymous
            or response_message.status != ChatMessage.Status.SUCCESS
            or not personalization_gate.enabled_for(user_id)
        ):
            return
        if not (
            settings.PERSONALIZATION_EVERY_MESSAGE
            or personalization_runtime.update_every_message(user_id)
        ):
            return
        personalization_runtime.queue_job(
            user_id, personalization_runtime.EVERY_MESSAGE, trace_id=trace_id
        )
    except Exception:
        logger.warning("Could not queue the personalization job", exc_info=True)


def _schedule_plain_shadow(
    actor,
    *,
    personalization,
    is_load_test: bool,
    response_message,
    text: str,
    core_prompt_id: str,
    msg_context,
    trace_id: str | None,
) -> None:
    """After a personalized answer has reached the user, queue the hidden plain answer to the same
    question (see `personalization/plain_shadow.py`). Never raises and never waits."""
    try:
        if (
            not trace_id
            or response_message.status != ChatMessage.Status.SUCCESS
            or not plain_shadow.eligible(
                user_id=actor.user_id,
                is_anonymous=actor.is_anonymous,
                is_load_test=is_load_test,
                personalized=bool((personalization.meta or {}).get("personalized")),
            )
        ):
            return
        plain_shadow.schedule(
            plain_shadow.ShadowRequest(
                text=text,
                core_prompt_id=core_prompt_id,
                context=msg_context,
                pair_trace_id=trace_id,
            )
        )
    except Exception:
        logger.warning("Could not schedule the plain shadow", exc_info=True)


def _is_stream_break_test_enabled() -> bool:
    return bool(getattr(settings, "CHAT_STREAM_BREAK_TESTING_ENABLED", settings.DEBUG))


def _sanitize_page_url(page_url: str) -> str:
    if not page_url:
        return ""
    parsed = urlsplit(page_url)
    return parsed.path or ""


def _is_client_event_rate_limited(user_id: str) -> bool:
    bucket = int(time.time() // CLIENT_STREAM_EVENT_WINDOW_SECONDS)
    cache_key = f"chat_client_event:{user_id}:{bucket}"
    if cache.add(cache_key, 1, timeout=CLIENT_STREAM_EVENT_WINDOW_SECONDS + 5):
        return False
    try:
        count = cache.incr(cache_key)
    except ValueError:
        cache.set(cache_key, 1, timeout=CLIENT_STREAM_EVENT_WINDOW_SECONDS + 5)
        return False
    return count > CLIENT_STREAM_EVENT_RATE_LIMIT


def _authenticate_actor_or_response(request, data):
    """Authenticate a request payload or return an error Response."""
    try:
        return authenticate_request(request, data)
    except UserTokenExpired:
        logger.warning("expired userId token")
        return Response({"error": "userId_expired"}, status=status.HTTP_401_UNAUTHORIZED)
    except (InvalidUserToken, AuthenticationRequired) as exc:
        logger.warning(f"invalid userId token: {exc}")
        return Response({"error": "invalid_userId"}, status=status.HTTP_401_UNAUTHORIZED)


_bt_config = get_braintrust_config()
_bt_logger = None


def _lab_compare_hidden(persistent_user_id, context) -> bool:
    """True when the plain arm of a lab compare asked for a hidden session and may have one.

    Honoured only on a lab deployment, for a signed-in user the personalization gate admits, on a
    request that turns personalization off; anywhere else `labCompare` is ignored."""
    if context.get("labCompare") is not True or context.get("personalizationMode") != "off":
        return False
    return (
        personalization_gate.enabled_for(persistent_user_id) and personalization_gate.lab_enabled()
    )


def _get_bt_logger():
    """Lazy-init Braintrust logger so load-test-only processes never touch BT."""
    if not settings.BRAINTRUST_LOGGING_ENABLED:
        return None
    global _bt_logger
    if _bt_logger is None:
        _bt_logger = braintrust.init_logger(project=_bt_config.project, api_key=_bt_config.api_key)
    return _bt_logger


def _create_traced_executor() -> concurrent.futures.Executor:
    """Create a ThreadPoolExecutor that preserves Braintrust span context.

    Braintrust's TracedThreadPoolExecutor copies the current trace span
    into the worker thread, so LLM calls on the background thread appear
    as children of the request-level span.
    """
    return braintrust.TracedThreadPoolExecutor(max_workers=1)


@api_view(["POST"])
def chat_stream_v2(request):
    """
    Simplified streaming chat endpoint with summary-based multi-turn context.

    POST /api/v2/chat/stream
    """
    start_time = time.time()

    serializer = ChatRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response(
            {"error": "Invalid request", "details": serializer.errors},
            status=status.HTTP_400_BAD_REQUEST,
        )

    data = serializer.validated_data

    actor = _authenticate_actor_or_response(request, data)
    if isinstance(actor, Response):
        return actor

    free_answer = False
    if actor.is_anonymous:
        remaining = anon_access.anon_answers_remaining(actor.user_id)
        if remaining == 0:
            return Response({"error": "login_required"}, status=status.HTTP_403_FORBIDDEN)
        free_answer = anon_access.gets_free_answer(
            (data.get("context") or {}).get("source", ""), remaining
        )

    progress_queue = queue.Queue(maxsize=STREAM_PROGRESS_QUEUE_MAXSIZE)
    stream_closed = False
    # In-process relay for the shared cancel flag. The SSE thread polls Postgres
    # (a sync context, where ORM calls are legal) and sets this; the agent thread
    # runs async and only ever reads the in-memory flag.
    cancel_event = threading.Event()
    appetizer_metrics = {}

    def run_appetizer():
        """Background thread: fast Haiku topic lookup, parallel to main agent."""
        t_start = time.time()
        logger.info(
            "Appetizer thread started at +%dms for: %s",
            int((t_start - start_time) * 1000),
            data["text"][:50],
        )
        try:
            from .router.router_service import RouterService, RouteType

            t_classify = time.time()
            if RouterService._deterministic_classify(data["text"]) == RouteType.TRANSLATION:
                appetizer_metrics.update(
                    {
                        "suppressed": True,
                        "reason": "translation",
                        "classify_ms": int((time.time() - t_classify) * 1000),
                        "total_ms": int((time.time() - t_start) * 1000),
                    }
                )
                return
            appetizer_metrics["classify_ms"] = int((time.time() - t_classify) * 1000)

            from .appetizer.appetizer_service import get_appetizer_service

            appetizer_service = get_appetizer_service()

            # Normalize locale to "he" for Hebrew interfaces. The frontend
            # sends navigator.language (e.g. "he-IL") and the widget
            # interface-lang attribute is "he"; both should produce Hebrew chips.
            raw_locale = context.get("locale", "")
            interface_lang = "he" if raw_locale.startswith("he") else raw_locale
            # Pass appetizer_metrics as the sink so the source decision (what was
            # returned and why, or why nothing was) is captured even when the
            # result is None — it is logged to Braintrust under metadata.appetizer.
            result = asyncio.run(
                appetizer_service.find_appetizer(
                    data["text"],
                    interface_lang=interface_lang,
                    metrics_sink=appetizer_metrics,
                )
            )
            logger.info("Appetizer result: %s (stream_closed=%s)", result, stream_closed)

            appetizer_metrics["suppressed"] = False
            appetizer_metrics["thread_total_ms"] = int((time.time() - t_start) * 1000)
            if result:
                appetizer_metrics.update(result.metrics)
                appetizer_metrics["topic_slugs"] = [t.topic_slug for t in result.topics]
            else:
                appetizer_metrics["topic_slugs"] = []

            if result and not stream_closed and not cancel_event.is_set():
                appetizer_payload = _build_appetizer_payload(result)
                appetizer_metrics["appetizer_data"] = appetizer_payload
                try:
                    ChatMessage.objects.filter(
                        message_id=data["messageId"],
                        session_id=data["sessionId"],
                        role=ChatMessage.Role.USER,
                    ).exclude(
                        processing_state__in=[
                            ChatMessage.ProcessingState.CANCELLING,
                            ChatMessage.ProcessingState.CANCELLED,
                        ]
                    ).update(appetizer_data=appetizer_payload)
                except Exception:
                    logger.debug("Could not persist appetizer data immediately")
                update = AgentProgressUpdate(
                    type="appetizer",
                    text=", ".join(t.topic_title for t in result.topics),
                    appetizer_data=appetizer_payload,
                )
                try:
                    progress_queue.put(update, timeout=0.5)
                    # User-perceived latency: request receipt → appetizer served.
                    # Seconds, one decimal. Only set when actually served.
                    appetizer_metrics["time_to_appetizer"] = round(time.time() - start_time, 1)
                except queue.Full:
                    pass
        except Exception:
            logger.exception("Appetizer thread failed")
            appetizer_metrics["error"] = True
            appetizer_metrics["thread_total_ms"] = int((time.time() - t_start) * 1000)

    # A load test uses another model and turns tracing off: not for logged-out
    # visitors, whose questions must stay traced.
    is_load_test = data.get("isLoadTest", False) and not actor.is_anonymous
    context = data.get("context", {})
    page_url = context.get("pageUrl", "")
    prompt_slugs = data.get("promptSlugs") or {}
    labs_enabled = context.get("labs", prompt_slugs.get("labs", False))

    appetizer_executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    appetizer_executor.submit(run_appetizer)
    turn_id = ChatMessage.generate_turn_id()

    # Create or get session with ownership validation
    hidden_defaults = (
        {"is_deleted": True, "deleted_at": timezone.now()}
        if _lab_compare_hidden(actor.user_id, context)
        else {}
    )
    session, _ = create_or_get_session(data["sessionId"], actor, **hidden_defaults)

    # Load summary for this session (if any)
    summary_text = load_session_summary(session)

    # Only core prompt slug is used for v2 streaming.
    core_prompt_slug = (prompt_slugs.get("corePromptSlug") or "").strip()
    if not core_prompt_slug:
        core_prompt_slug = settings.CORE_PROMPT_SLUG

    # Save user message
    user_message = save_user_message(
        session=session,
        actor=actor,
        message_id=data["messageId"],
        turn_id=turn_id,
        content=data["text"],
        client_timestamp=data["timestamp"],
        page_url=page_url,
        locale=context.get("locale", ""),
        client_version=context.get("clientVersion", ""),
    )
    if appetizer_metrics.get("appetizer_data"):
        user_message.appetizer_data = appetizer_metrics["appetizer_data"]
        user_message.save(update_fields=["appetizer_data"])
    _mark_turn_started(user_message.id)

    personalization = personalization_runtime.context_for_request(
        actor.user_id,
        plain=context.get("personalizationMode") == "off",
        message_id=data["messageId"],
    )

    msg_context = MessageContext(
        summary_text=summary_text,
        page_url=page_url or None,
        report_text=report_context(data["sessionId"], actor.user_id_candidates),
        session_id=data["sessionId"],
        # Note: Anthropic endpoint reads origin from X-Origin header (anthropic_views.py).
        origin=resolve_origin(context.get("origin")),
        is_staff=context.get("isStaff", False),
        labs=labs_enabled,
        user_id=actor.user_id,
        sefaria_user_id=actor.sefaria_user_id,
        encrypted_user_token=actor.encrypted_token,
        turn_number=_compute_turn_count(data["sessionId"]) + 1,
        profile_text=personalization.profile_text,
        instructions_text=personalization.instructions_text,
        personalization_meta=personalization.meta or None,
    )

    def generate_sse():
        """Generator that yields SSE events for a single chat turn.

        Runs the agent on a background thread (since the Agent SDK is async)
        and bridges progress updates to the main thread via a queue. The main
        thread consumes the queue and yields SSE events to the client.

        Lifecycle:
          1. Start agent on background thread
          2. Stream progress events as they arrive
          3. Wait for agent to finish
          4. On error  → log, persist error message, yield error event
          5. On success → update summary, persist messages, yield final event
        """
        nonlocal stream_closed
        sse_start = time.time()

        def sse_elapsed():
            return int((time.time() - start_time) * 1000)

        logger.info(
            "SSE generator started at +%dms (appetizer has been running for %dms)",
            sse_elapsed(),
            int((sse_start - start_time) * 1000),
            extra={"session_id": data["sessionId"], "turn_id": turn_id},
        )
        result_holder = {"response": None, "error": None, "cancelled": False}
        assistant_persisted = False
        final_event_sent = False

        # Initialize the auxiliary-LLM cost accumulator in the outer context so
        # the agent thread (via copy_context) can attribute guardrail/router
        # costs to this turn. Summary cost is tracked separately via
        # SummaryResult.cost_usd.
        cost_accumulator = init_cost_accumulator()

        def on_progress(update: AgentProgressUpdate):
            if stream_closed:
                return
            try:
                progress_queue.put(update, timeout=0.1)
            except queue.Full:
                logger.warning(
                    "Dropping stream progress update after queue saturation",
                    extra={"session_id": data["sessionId"], "turn_id": turn_id},
                )

        def relay_cancel_if_flagged() -> bool:
            """Move a cancel set by any pod onto this turn's agent thread.

            The flag lives in the database because the pod serving POST
            /chat/cancel is not necessarily the one running this stream. Once
            relayed, cancel_event is what the agent's should_cancel checkpoints
            actually read. Cheap to call repeatedly: after the first hit the
            in-memory event short-circuits the query.
            """
            if cancel_event.is_set():
                return True
            if not _is_turn_cancelled(user_message.id):
                return False
            cancel_event.set()
            logger.info(
                "Cancel flag observed; signalling agent",
                extra={"session_id": data["sessionId"], "turn_id": turn_id},
            )
            return True

        def run_agent():
            """Background thread: runs the async agent and captures the result."""
            # Bind the outer accumulator into this thread's context so
            # guardrail/router (invoked via asyncio.to_thread inside the agent)
            # can record costs. Normal path's ctx.run() already copies the
            # ContextVar; the load-test path intentionally skips copy_context
            # to isolate Braintrust state, so an explicit bind is required.
            bind_cost_accumulator(cost_accumulator)
            try:
                conversation = [ConversationMessage(role="user", content=data["text"])]
                agent = get_agent_service(is_load_test=is_load_test)

                async def _send():
                    return await agent.send_message(
                        messages=conversation,
                        core_prompt_id=core_prompt_slug,
                        on_progress=on_progress,
                        context=msg_context,
                        should_cancel=cancel_event.is_set,
                    )

                if is_load_test:
                    with suppress_tracing():
                        result_holder["response"] = asyncio.run(_send())
                else:
                    result_holder["response"] = asyncio.run(_send())
            except TurnCancelled:
                result_holder["cancelled"] = True
                if stream_closed:
                    _mark_turn_cancelled(user_message.id)
                logger.info(
                    "Agent turn cancelled by user",
                    extra={"session_id": data["sessionId"], "turn_id": turn_id},
                )
            except Exception as e:
                logger.exception("Agent error in streaming endpoint")
                result_holder["error"] = str(e)
            finally:
                if not is_load_test:
                    _flush_braintrust()
                # Sentinel: signals the main thread that the agent is done
                while not stream_closed:
                    try:
                        progress_queue.put(None, timeout=0.1)
                        break
                    except queue.Full:
                        continue

        # For load tests, run in a clean context to prevent Braintrust span
        # leaking from the main thread.  Normal requests preserve contextvars
        # so Braintrust traces propagate correctly.
        relay_cancel_if_flagged()
        if is_load_test:
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
            _mark_turn_running(user_message.id)
            future = executor.submit(run_agent)
        else:
            ctx = contextvars.copy_context()
            executor = _create_traced_executor()
            _mark_turn_running(user_message.id)
            future = executor.submit(ctx.run, run_agent)

        first_event_yielded = False

        try:
            # Flush reverse-proxy buffers. Many proxies (nginx, gunicorn,
            # cloud load balancers) buffer the first 4-8KB before forwarding.
            # This SSE comment is ignored by EventSource but forces the buffer
            # to flush so subsequent events stream in real-time.
            logger.info(
                "SSE proxy flush at +%dms, queue size=%d",
                sse_elapsed(),
                progress_queue.qsize(),
                extra={"session_id": data["sessionId"], "turn_id": turn_id},
            )
            yield ": " + " " * 4096 + "\n\n"

            # --- Stream progress events to the client ---
            silent_since = time.time()
            last_cancel_poll = time.time()
            while True:
                # Poll the cancel flag on a timer rather than only when the
                # queue runs dry. A turn that is working emits progress
                # continuously, so the queue.Empty branch below may never be
                # reached — and the stop would go unnoticed until the agent had
                # finished, and billed for, an answer nobody is waiting for.
                now = time.time()
                if now - last_cancel_poll >= STREAM_CANCEL_POLL_SECONDS:
                    last_cancel_poll = now
                    if relay_cancel_if_flagged():
                        break

                try:
                    update = progress_queue.get(timeout=STREAM_CANCEL_POLL_SECONDS)
                    silent_since = time.time()

                    # None sentinel means the agent thread finished
                    if update is None:
                        break

                    if not first_event_yielded:
                        logger.info(
                            "SSE first event at +%dms, type=%s",
                            sse_elapsed(),
                            update.type,
                            extra={"session_id": data["sessionId"], "turn_id": turn_id},
                        )
                        first_event_yielded = True

                    # Build the SSE payload, including optional tool-call fields
                    event_data = {
                        "type": update.type,
                        "text": update.text,
                    }

                    if update.tool_name:
                        event_data["toolName"] = update.tool_name
                    if update.tool_input:
                        event_data["toolInput"] = update.tool_input
                    if update.description:
                        event_data["description"] = update.description
                    if update.is_error is not None:
                        event_data["isError"] = update.is_error
                    if update.output_preview:
                        event_data["outputPreview"] = update.output_preview
                    if update.appetizer_data:
                        event_data["appetizerData"] = update.appetizer_data
                    if update.ref_data:
                        event_data["refData"] = update.ref_data

                    _mark_turn_heartbeat(user_message.id)
                    # Final-answer text goes out as its own event so the
                    # client can render it as it streams.
                    event_name = "partial" if update.type == "content_delta" else "progress"
                    yield f"event: {event_name}\ndata: {json.dumps(event_data)}\n\n"

                except queue.Empty:
                    # The agent is quiet. Cancellation is handled at the top of
                    # the loop, so there is nothing to do here but keep the
                    # connection alive.
                    if time.time() - silent_since < STREAM_KEEPALIVE_INTERVAL_SECONDS:
                        continue

                    # Genuinely idle — send a keepalive to prevent
                    # proxies/load-balancers from closing the connection
                    silent_since = time.time()
                    _mark_turn_heartbeat(user_message.id)
                    yield ": keepalive\n\n"

            latency_ms = int((time.time() - start_time) * 1000)
            logging_service = get_turn_logging_service()

            # An accepted stop fences all late results, including a worker that
            # has not yet finished shutdown. Committed completion wins instead.
            if result_holder["cancelled"] or _is_turn_cancelled(user_message.id):
                _mark_turn_cancelled(user_message.id)
                logger.info(
                    "Turn cancelled; no assistant message persisted (agent_returned_response=%s)",
                    result_holder["response"] is not None,
                    extra={
                        "session_id": data["sessionId"],
                        "turn_id": turn_id,
                        "latency_ms": latency_ms,
                    },
                )
                yield f"event: cancelled\ndata: {json.dumps({'messageId': data['messageId']})}\n\n"
                final_event_sent = True
                return

            # --- Error path: persist an error message and notify client ---
            if result_holder["error"]:
                logger.error(f"Agent error: {result_holder['error']}")

                with transaction.atomic():
                    locked_message = ChatMessage.objects.select_for_update().get(pk=user_message.pk)
                    if locked_message.processing_state in (
                        ChatMessage.ProcessingState.CANCELLED,
                        ChatMessage.ProcessingState.CANCELLING,
                    ):
                        raise TurnCancelled()
                    error_msg = logging_service.record_error_message(
                        session_id=data["sessionId"],
                        actor=actor,
                        turn_id=turn_id,
                        latency_ms=latency_ms,
                        error_text=ERROR_FALLBACK_MESSAGE,
                    )

                    user_message.response_message = error_msg
                    user_message.save(update_fields=["response_message"])
                    assistant_persisted = True
                    _mark_turn_failed(user_message.id, result_holder["error"])
                logger.info(
                    "Assistant row persisted after agent error",
                    extra={
                        "session_id": data["sessionId"],
                        "turn_id": turn_id,
                        "response_message_id": error_msg.message_id,
                    },
                )

                yield f"event: error\ndata: {json.dumps({'error': INTERNAL_ERROR_MESSAGE})}\n\n"
                final_event_sent = True
                logger.info(
                    "Final SSE error sent",
                    extra={"session_id": data["sessionId"], "turn_id": turn_id},
                )
                return

            # --- Success path: persist first, then do non-fatal session/summary work ---
            agent_response = result_holder["response"]
            logger.info(
                "Agent completed",
                extra={
                    "session_id": data["sessionId"],
                    "turn_id": turn_id,
                    "trace_id": agent_response.trace_id,
                },
            )

            if appetizer_metrics and agent_response.trace_id:
                try:
                    bt_logger = _get_bt_logger()
                    if bt_logger:
                        span_kwargs = {"metadata": {"appetizer": appetizer_metrics}}
                        # Emit time_to_appetizer as an aggregatable numeric metric
                        # (avg/percentiles in Braintrust), not just a metadata blob.
                        if "time_to_appetizer" in appetizer_metrics:
                            span_kwargs["metrics"] = {
                                "time_to_appetizer": appetizer_metrics["time_to_appetizer"]
                            }
                        bt_logger.update_span(id=agent_response.trace_id, **span_kwargs)
                except Exception:
                    logger.debug("Could not attach appetizer metrics to trace")

            # Fold aux LLM costs captured so far (guardrail + router, run on the
            # agent thread) into the turn total before persisting. Summary runs
            # below and pushes its own cost via the accumulator; we back-patch
            # the persisted row from the accumulator delta after summary.
            aux_cost_at_persist = cost_accumulator.total
            if aux_cost_at_persist > 0:
                agent_response.total_cost_usd = (
                    agent_response.total_cost_usd or 0.0
                ) + aux_cost_at_persist

            with transaction.atomic():
                locked_message = ChatMessage.objects.select_for_update().get(pk=user_message.pk)
                if locked_message.processing_state in (
                    ChatMessage.ProcessingState.CANCELLED,
                    ChatMessage.ProcessingState.CANCELLING,
                ):
                    raise TurnCancelled()
                logging_result = logging_service.persist_assistant_response(
                    user_message=user_message,
                    agent_response=agent_response,
                    latency_ms=latency_ms,
                    model_name=agent_response.model or "unknown",
                    personalization=_personalization_record(notice=personalization.notice),
                )
                response_message = logging_result.response_message
                if free_answer and response_message.status == ChatMessage.Status.SUCCESS:
                    response_message.free_answer = True
                    response_message.save(update_fields=["free_answer"])
                assistant_persisted = True
                _mark_turn_completed(user_message.id)

            logger.info(
                "Assistant row persisted",
                extra={
                    "session_id": data["sessionId"],
                    "turn_id": turn_id,
                    "response_message_id": response_message.message_id,
                },
            )

            summary_text = None
            try:
                summary_service = get_summary_service()
                new_summary = summary_service.update_summary(
                    session=session,
                    new_user_message=data["text"],
                    new_assistant_response=agent_response.content,
                )
                summary_text = new_summary.to_prompt_text()

                # Back-patch any cost added since persist (summary, in practice).
                post_persist_delta = cost_accumulator.total - aux_cost_at_persist
                if post_persist_delta > 0:
                    agent_response.total_cost_usd = (
                        agent_response.total_cost_usd or 0.0
                    ) + post_persist_delta
                    response_message.total_cost_usd = Decimal(str(agent_response.total_cost_usd))
                    response_message.save(update_fields=["total_cost_usd"])
                    logging_result.stats["totalCostUsd"] = agent_response.total_cost_usd
            except Exception:
                logger.exception("Summary update failed after agent success")

            try:
                logging_service.update_session_success(
                    session=session,
                    user_message=user_message,
                    agent_response=agent_response,
                    summary_text=summary_text,
                )
                session.refresh_from_db()
            except Exception:
                logger.exception("Session update failed after assistant persist")

            _queue_personalization_job(
                actor,
                actor.user_id,
                plain=context.get("personalizationMode") == "off",
                response_message=response_message,
                trace_id=agent_response.trace_id,
            )

            final_data = _build_response_payload(
                response_message=response_message,
                session_id=data["sessionId"],
                turn_count=_compute_turn_count(data["sessionId"]),
                trace_id=agent_response.trace_id,
                stats=logging_result.stats,
                narration_messages=logging_result.narration_messages,
                personalization_notice=personalization.notice,
            )
            final_data.update(_anon_payload_fields(actor))

            if (
                context.get("forceStreamBreakBeforeFinal", False)
                and _is_stream_break_test_enabled()
            ):
                test_exc = RuntimeError("Forced stream break before final SSE for testing")
                logger.error(
                    "Forcing stream break before final SSE for testing",
                    extra={
                        "session_id": data["sessionId"],
                        "turn_id": turn_id,
                        "response_message_id": response_message.message_id,
                    },
                )
                raise test_exc

            yield f"event: message\ndata: {json.dumps(final_data)}\n\n"
            final_event_sent = True
            logger.info(
                "Final SSE sent",
                extra={
                    "session_id": data["sessionId"],
                    "turn_id": turn_id,
                    "response_message_id": response_message.message_id,
                },
            )
            # The answer has been handed to the client: only now queue the hidden plain answer.
            _schedule_plain_shadow(
                actor,
                personalization=personalization,
                is_load_test=is_load_test,
                response_message=response_message,
                text=data["text"],
                core_prompt_id=core_prompt_slug,
                msg_context=msg_context,
                trace_id=agent_response.trace_id,
            )
        except TurnCancelled:
            relay_cancel_if_flagged()
            _mark_turn_cancelled(user_message.id)
            final_event_sent = True
            yield f"event: cancelled\ndata: {json.dumps({'messageId': data['messageId']})}\n\n"
        except (BrokenPipeError, ConnectionResetError, GeneratorExit):
            if not final_event_sent:
                logger.warning(
                    "Client disconnected before final send",
                    extra={
                        "session_id": data["sessionId"],
                        "turn_id": turn_id,
                        "assistant_persisted": assistant_persisted,
                        "agent_completed": result_holder["response"] is not None,
                    },
                )
                # The browser hangs up as soon as its cancel POST returns, which
                # can be sooner than the next poll above. Relay the flag here
                # too: future.cancel() cannot interrupt a thread that is already
                # running, so without this the agent would run the turn to
                # completion and bill for it. Deliberately conditional on the
                # flag — an ordinary disconnect (closed tab, dropped wifi) must
                # still finish and persist, or chat_recover_v2 has nothing to
                # hand back when the user returns.
                try:
                    relay_cancel_if_flagged()
                except Exception:
                    logger.exception("Could not relay cancel flag after disconnect")
            raise
        finally:
            stream_closed = True
            if not future.done():
                future.cancel()
            elif future.done():
                try:
                    future.result(timeout=0)
                except Exception:
                    pass
            executor.shutdown(wait=False)
            appetizer_executor.shutdown(wait=False)
            # Clear the ContextVar so the next request on this reused WSGI
            # thread can't accidentally read a stale accumulator before its
            # own init_cost_accumulator() call.
            reset_cost_accumulator()

    response = StreamingHttpResponse(generate_sse(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"

    return response


@api_view(["POST"])
def chat_recover_v2(request):
    """Recover a response that may have been persisted after stream failure."""
    serializer = RecoveryRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response(
            {"error": "Invalid request", "details": serializer.errors},
            status=status.HTTP_400_BAD_REQUEST,
        )

    data = serializer.validated_data
    actor = _authenticate_actor_or_response(request, data)
    if isinstance(actor, Response):
        return actor

    user_message = (
        ChatMessage.objects.select_related("response_message")
        .filter(
            message_id=data["messageId"],
            session_id=data["sessionId"],
            user_id__in=actor.user_id_candidates,
            role=ChatMessage.Role.USER,
        )
        .first()
    )
    if user_message is None:
        return Response(
            {
                "status": "pending",
                "requestFound": False,
                "heartbeatTimeoutMs": STREAM_HEARTBEAT_TIMEOUT_MS,
            }
        )

    response_message = user_message.response_message
    if response_message is None and user_message.turn_id:
        response_message = (
            ChatMessage.objects.filter(
                session_id=user_message.session_id,
                turn_id=user_message.turn_id,
                role=ChatMessage.Role.ASSISTANT,
            )
            .order_by("-server_timestamp")
            .first()
        )
        if response_message is not None:
            user_message.response_message = response_message
            user_message.save(update_fields=["response_message"])

    if response_message is None:
        if user_message.processing_state == ChatMessage.ProcessingState.CANCELLED:
            return Response(
                {
                    "status": "cancelled",
                    "requestFound": True,
                    "processingState": user_message.processing_state,
                }
            )
        if user_message.processing_state in (
            ChatMessage.ProcessingState.STARTED,
            ChatMessage.ProcessingState.RUNNING,
            ChatMessage.ProcessingState.CANCELLING,
        ):
            return Response(_build_recovery_status_payload(user_message))
        if user_message.processing_state == ChatMessage.ProcessingState.FAILED:
            return Response(
                {
                    "status": "failed",
                    "requestFound": True,
                    "processingState": user_message.processing_state,
                    "heartbeatTimeoutMs": STREAM_HEARTBEAT_TIMEOUT_MS,
                    "error": user_message.processing_error or "",
                }
            )
        return Response(
            {
                "status": "pending",
                "requestFound": True,
                "processingState": user_message.processing_state or "",
                "heartbeatTimeoutMs": STREAM_HEARTBEAT_TIMEOUT_MS,
            }
        )

    stats = get_turn_logging_service().build_stats_from_message(response_message)
    narration_messages = (
        ChatMessage.objects.filter(
            turn_id=user_message.turn_id,
            message_kind=ChatMessage.MessageKind.NARRATION,
        ).order_by("server_timestamp")
        if user_message.turn_id
        else []
    )
    # The notice the answer was shown with comes back on the lab only, like history.
    stored_notice = False
    if personalization_gate.lab_enabled():
        stored_notice = response_message.personalization_shown()
        # An answer saved before the message kept it: the settings row still knows the notice turn.
        stored_notice = stored_notice or personalization_runtime.notice_for_message(
            user_message.user_id, user_message.message_id
        )
    payload = _build_response_payload(
        response_message=response_message,
        session_id=user_message.session_id,
        turn_count=_compute_turn_count(user_message.session_id),
        stats=stats,
        recovered=True,
        narration_messages=narration_messages,
        personalization_notice=stored_notice,
    )
    payload.update(_anon_payload_fields(actor))
    recovery_status = (
        "failed" if response_message.status == ChatMessage.Status.FAILED else "complete"
    )

    return Response(
        {
            "status": recovery_status,
            "requestFound": True,
            "message": payload,
            "error": response_message.content
            if response_message.status == ChatMessage.Status.FAILED
            else "",
            "processingState": user_message.processing_state or "",
            "heartbeatTimeoutMs": STREAM_HEARTBEAT_TIMEOUT_MS,
        }
    )


@api_view(["POST"])
def chat_cancel_v2(request):
    """Fence an in-flight turn immediately, then interrupt its worker asynchronously.

    POST /api/v2/chat/cancel

    Writes the cancel flag to Postgres rather than to process memory: the pod
    handling this request is not necessarily the pod streaming the turn, and the
    streaming pod polls this row (see STREAM_CANCEL_POLL_SECONDS).
    """
    serializer = CancelRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response(
            {"error": "Invalid request", "details": serializer.errors},
            status=status.HTTP_400_BAD_REQUEST,
        )

    data = serializer.validated_data
    actor = _authenticate_actor_or_response(request, data)
    if isinstance(actor, Response):
        return actor

    with transaction.atomic():
        user_message = (
            ChatMessage.objects.select_for_update()
            .filter(
                message_id=data["messageId"],
                session_id=data["sessionId"],
                user_id__in=actor.user_id_candidates,
                role=ChatMessage.Role.USER,
            )
            .first()
        )
        if user_message is None:
            return Response({"status": "not_found"}, status=status.HTTP_404_NOT_FOUND)
        state = user_message.processing_state
        if state in (
            ChatMessage.ProcessingState.STARTED,
            ChatMessage.ProcessingState.RUNNING,
            ChatMessage.ProcessingState.CANCELLING,
        ):
            _mark_turn_cancelled(user_message.id)
            state = ChatMessage.ProcessingState.CANCELLED
        outcome = {
            ChatMessage.ProcessingState.CANCELLING: "cancelling",
            ChatMessage.ProcessingState.CANCELLED: "cancelled",
            ChatMessage.ProcessingState.COMPLETED: "complete",
            ChatMessage.ProcessingState.FAILED: "failed",
        }.get(state, "not_running")
        return Response({"status": outcome, "processingState": state})


@api_view(["POST"])
def anon_claim_v2(request):
    """
    After a logged-out visitor logs in or signs up, move their chats to the user.

    POST /api/v2/anon/claim  {userId: <encrypted user token>, anonId: <the visitor's ID>}

    Only a valid user token can claim, so nobody can move chats into someone
    else's account. Claiming again moves nothing.
    """
    serializer = AnonClaimRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response(
            {"error": "Invalid request", "details": serializer.errors},
            status=status.HTTP_400_BAD_REQUEST,
        )

    data = serializer.validated_data
    actor = _authenticate_actor_or_response(request, {"userId": data["userId"]})
    if isinstance(actor, Response):
        return actor

    anon_user_id = anonymous_user_id(data["anonId"])
    with transaction.atomic():
        claimed = ChatSession.objects.filter(user_id=anon_user_id, is_deleted=False).update(
            user_id=actor.user_id
        )
        ChatMessage.objects.filter(user_id=anon_user_id).update(user_id=actor.user_id)

    return Response({"claimedSessions": claimed})


@api_view(["POST"])
def chat_client_event_v2(request):
    """Ingest browser-side stream telemetry into server logs."""
    serializer = ClientStreamEventSerializer(data=request.data)
    if not serializer.is_valid():
        return Response(
            {"error": "Invalid request", "details": serializer.errors},
            status=status.HTTP_400_BAD_REQUEST,
        )

    data = serializer.validated_data
    actor = _authenticate_actor_or_response(request, data)
    if isinstance(actor, Response):
        return actor

    context = data.get("context") or {}
    if _is_client_event_rate_limited(actor.user_id):
        return Response({"success": True, "sampled": False})

    log_payload = {
        "session_id": data["sessionId"],
        "message_id": data["messageId"],
        "user_id": actor.user_id,
        "event": data["event"],
        "error": data.get("error", ""),
        "page_url": _sanitize_page_url(context.get("pageUrl", "")),
        "client_version": context.get("clientVersion", ""),
        "locale": context.get("locale", ""),
    }
    logger.warning("Client stream telemetry", extra=log_payload)
    return Response({"success": True})


@api_view(["GET"])
def prompt_defaults(request):
    """Return default Braintrust prompt slugs for client settings."""
    return Response(
        {
            "corePromptSlug": settings.CORE_PROMPT_SLUG,
            "labs": False,
        }
    )


@api_view(["POST"])
def chat_feedback_v2(request):
    """Capture user feedback for the latest chat trace in Braintrust.

    POST /api/v2/chat/feedback

    Feedback is accepted only for a session owned by the authenticated actor, and
    the logged user is the authenticated actor rather than the request payload.
    """
    serializer = FeedbackRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response(
            {"error": "Invalid request", "details": serializer.errors},
            status=status.HTTP_400_BAD_REQUEST,
        )

    data = serializer.validated_data
    actor = _authenticate_actor_or_response(request, data)
    if isinstance(actor, Response):
        return actor

    session_owned = ChatSession.objects.filter(
        session_id=data["sessionId"],
        user_id__in=actor.user_id_candidates,
    ).exists()
    if not session_owned:
        return Response({"error": "forbidden"}, status=status.HTTP_403_FORBIDDEN)

    # The feedback must refer to a message that exists in that owned session.
    message_in_session = ChatMessage.objects.filter(
        message_id=data["messageId"],
        session_id=data["sessionId"],
    ).exists()
    if not message_in_session:
        return Response({"error": "forbidden"}, status=status.HTTP_403_FORBIDDEN)

    bt_logger = _get_bt_logger()

    feedback_reason = (data.get("feedbackReason") or "").strip()
    score = data["score"]
    comment = (data.get("comment") or "").strip()

    try:
        # Log feedback in Braintrust's feedback system
        # Update trace metadata so feedback appears in the same metadata blob in the UI
        # (that blob is span metadata set at message-creation time)
        # This allows us to easily view feedback metadata in the UI.
        if bt_logger is not None:
            feedback_metadata = {
                "feedback": score,
                "feedback_reason": feedback_reason,
                "feedback_comment": comment,
                "session_id": data["sessionId"],
                "user_id": actor.user_id,
                "message_id": data["messageId"],
            }
            try:
                bt_logger.update_span(id=data["traceId"], metadata=feedback_metadata)
            except Exception as _e:
                logger.debug("Could not update span metadata with feedback metadata: %s", _e)
    except Exception as e:
        logger.error(f"❌ Failed to log feedback: {e}")
        return Response(
            {"error": "feedback_log_failed"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )

    return Response({"success": True})
