"""Process-level plumbing for the request path: what personalization adds to a turn. Nothing here
may fail a chat turn."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from django.conf import settings

from ..prompts import chapters
from . import config, gate, profile_store, tracing
from .core_slots import CORE_KEYS
from .parsing import escape_block

logger = logging.getLogger(__name__)

CHAPTER = "personalization_answer"


@dataclass
class PersonalizationContext:
    """The blocks a turn's prompt gets from personalization, plus its trace metadata."""

    instructions_text: str | None = None
    profile_text: str | None = None
    meta: dict = field(default_factory=dict)
    notice: bool = False


def notice_for_message(user_id: str, message_id: str | None) -> bool:
    """Whether the turn that answered this user message showed the notice. Kept in the
    database, not process memory, so the recover path can repeat it from any worker."""
    try:
        return profile_store.notice_shown_for(user_id, message_id)
    except Exception:
        return False


def context_for_request(
    user_id: str, *, plain: bool, message_id: str | None = None
) -> PersonalizationContext:
    """What to add to this turn's prompt: the user's Instructions and Profile, each only when its
    switch is on and its text is not empty. `plain=True` (the plain arm of the dual display) never
    returns blocks and never consumes the notice. Any failure gives an unpersonalized turn."""
    if plain or not gate.enabled_for(user_id):
        return PersonalizationContext()
    try:
        settings_row = profile_store.get_settings(user_id)
        instructions = (
            escape_block(settings_row.instructions_text or "")
            if settings_row.instructions_enabled
            else ""
        )
        profile = ""
        sections = []
        if settings_row.profile_enabled:
            sections = profile_store.get_sections(user_id)
            profile = escape_block(profile_store.render_profile(sections))
        if not instructions and not profile:
            return PersonalizationContext()

        # Every turn that carries the Profile block shows the notice; the widget keeps it up for the
        # chat and hides it for good once the reader dismisses it (Penina, 2026-12-20).
        notice = bool(profile)
        if notice:
            profile_store.record_notice_turn(user_id, message_id)
        meta = {
            "personalized": True,
            "profile_on": settings_row.profile_enabled,
            "instructions_on": settings_row.instructions_enabled,
            "profile_revision": settings_row.profile_revision,
            "chapter_sha": chapters.chapter_sha(CHAPTER),
            "notice_shown": notice,
            # What the Profile added, as codes and numbers only (no Profile or Instructions text):
            # the core slot of each section used ("dynamic" for the rest), the Profile block's
            # length, and the user's newest Profile run (the run this turn triggers is added to
            # the trace as `profile_update` when it finishes).
            "profile_sections": [s.key if s.key in CORE_KEYS else "dynamic" for s in sections]
            if profile
            else [],
            "profile_chars": len(profile),
            "instructions_present": bool(instructions),
            "profile_last_update": profile_store.last_run(user_id),
        }
        meta["prompt_versions"] = {CHAPTER: chapters.chapter_source(CHAPTER)}
        if gate.lab_enabled() or getattr(settings, "PERSONALIZATION_TRACE_INJECTED", False):
            meta["profile_injected"] = profile
            meta["instructions_injected"] = instructions
        return PersonalizationContext(
            instructions_text=instructions or None,
            profile_text=profile or None,
            meta=meta,
            notice=notice,
        )
    except Exception:
        logger.warning("Personalization failed; answering without it", exc_info=True)
        return PersonalizationContext()


EVERY_MESSAGE = "every_message"


def update_every_message(user_id: str) -> bool:
    """The user's lab testing switch: run the job after every reply. A tester's own choice, but it
    works only where the testing tools are shown (`gate.lab_enabled()`): elsewhere the switch is
    invisible and must do nothing, even if stored on."""
    try:
        return gate.lab_enabled() and bool(profile_store.get_settings(user_id).update_every_message)
    except Exception:
        return False


_pool: ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()
_user_queues: dict[str, deque[str]] = {}  # users with a drain task queued or running
# The trace of the newest turn behind each queued (user, trigger): the run's result goes there.
_trace_ids: dict[tuple[str, str], str] = {}
# When each queued (user, trigger) was last asked for, on the monotonic clock: the newest reply it
# covers. The run's timings in its trace are measured from it.
_queued_at: dict[tuple[str, str], float] = {}
_idle = threading.Condition()
_pending = 0


def _get_pool() -> ThreadPoolExecutor:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(
                max_workers=config.get().pool_workers, thread_name_prefix="personalization-job"
            )
        return _pool


def _run_job(
    user_id: str, trigger: str, trace_id: str | None = None, queued_at: float | None = None
) -> None:
    from . import profile_job

    result = None
    span = None
    started = time.monotonic()
    try:
        span = tracing.start_job_span(tracing.get_logger(), user_id, trigger)
        result = profile_job.run_profile_job(user_id, trigger)
    except Exception:
        logger.warning("Personalization job failed (trigger=%s)", trigger, exc_info=True)
    finally:
        timing = _timing(queued_at, started, time.monotonic())
        tracing.end_job_span(span, result, timing)
        tracing.attach_to_turn(trace_id, result, timing)
        try:
            from django.db import connections

            connections.close_all()
        except Exception:
            logger.debug("Could not close database connections", exc_info=True)


def _timing(queued_at: float | None, started: float, finished: float) -> dict:
    """How long the run waited in the queue, ran, and took in all from the reply that queued it
    (milliseconds; the wait and the total are None when the queue time is unknown)."""

    def ms(seconds: float) -> int:
        return round(seconds * 1000)

    return {
        "wait_ms": ms(started - queued_at) if queued_at is not None else None,
        "run_ms": ms(finished - started),
        "total_ms": ms(finished - queued_at) if queued_at is not None else None,
    }


def _drain(user_id: str) -> None:
    """Run one user's queued triggers in the order they came in, then let the user go."""
    global _pending
    while True:
        with _pool_lock:
            queue = _user_queues[user_id]
            if not queue:
                del _user_queues[user_id]
                return
            trigger = queue.popleft()
            trace_id = _trace_ids.pop((user_id, trigger), None)
            queued_at = _queued_at.pop((user_id, trigger), None)
        try:
            _run_job(user_id, trigger, trace_id, queued_at)
        finally:
            with _idle:
                _pending -= 1
                _idle.notify_all()


def queue_job(user_id: str, trigger: str, trace_id: str | None = None) -> None:
    """Queue a Profile job on a small background pool (2 workers). One user's jobs run one at a
    time, in the order queued. Never blocks the reply and never raises.
    A job reads all of the user's prompts, so a trigger already waiting for this user (not the one
    running) absorbs the new one: one more run still follows the running one. `trace_id`, the
    turn that triggered the job, gets the run's status and cost (`profile_update`)."""
    global _pending
    try:
        if not profile_store.get_settings(user_id).profile_enabled:
            return  # the job would do nothing: one cheap read saves the queue slot
    except Exception:
        logger.debug("Could not read the Profile switch; queueing anyway", exc_info=True)
    try:
        with _pool_lock:
            queue = _user_queues.get(user_id)
            # The timings follow the turn whose trace gets the result: a traced turn moves the stamp
            # to its reply; an untraced one only sets it when none is there.
            if trace_id:
                _queued_at[(user_id, trigger)] = time.monotonic()
            else:
                _queued_at.setdefault((user_id, trigger), time.monotonic())
            if queue is not None and trigger in queue:
                if trace_id:
                    _trace_ids[(user_id, trigger)] = trace_id  # the waiting run covers this turn
                return  # the same job is already waiting: it will read these prompts too
            if trace_id:
                _trace_ids[(user_id, trigger)] = trace_id
            with _idle:
                _pending += 1
            if queue is not None:
                queue.append(trigger)  # a worker is already draining this user
                return
            _user_queues[user_id] = deque([trigger])
        try:
            _get_pool().submit(_drain, user_id)
        except Exception:
            with _pool_lock:
                _user_queues.pop(user_id, None)
                _trace_ids.pop((user_id, trigger), None)
                _queued_at.pop((user_id, trigger), None)
            raise
    except Exception:
        with _idle:
            _pending = max(0, _pending - 1)
            _idle.notify_all()
        logger.warning("Could not queue the personalization job", exc_info=True)


def wait_for_idle(timeout: float = 10.0) -> bool:
    """Block until every queued job has finished (for tests). False on timeout."""
    with _idle:
        return _idle.wait_for(lambda: _pending == 0, timeout)
