"""The hidden plain comparison answer: after a personalized turn has streamed to the user, the same
question runs once more without the Profile and Instructions, in the background, so the two answers
can be compared in Braintrust.

The plain answer is never shown, never saved as a ChatMessage (so never in history, recover or
summaries) and never read by the Profile job. It runs the same agent pipeline as a turn (guardrail,
router, tools, prompts), read-only: tools that change the user's account refuse. It is its own
Braintrust trace (tag `plain_shadow`, `metadata.plain_shadow = true`, `pair_trace_id`), and the
personalized turn's trace gets `plain_shadow` (status, trace id, cost) when it is settled.

Limits, all in `config.py`: a sampling rate, a site-wide daily cap (counted in `LabQuota`, scope
`plain_shadow`), a bounded pool with a bounded queue (a full queue drops the run, never blocks or
grows), and a timeout per run. Nothing here may fail or delay a chat turn.
"""

from __future__ import annotations

import asyncio
import contextvars
import dataclasses
import hashlib
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING

from django.conf import settings
from django.utils import timezone

from ...sefaria_base_url import request_sefaria_base_url, use_sefaria_base_url
from . import config, quota, tracing

if TYPE_CHECKING:
    from ..agent.contracts import MessageContext

logger = logging.getLogger(__name__)

QUOTA_SCOPE = "plain_shadow"

# Statuses written to the personalized turn's trace (`metadata.plain_shadow.status`).
NOT_SAMPLED = "not_sampled"  # the rate left this turn out
DROPPED = "dropped"  # the queue was full
OVER_LIMIT = "over_limit"  # the daily cap was reached
DONE = "done"
FAILED = "failed"
TIMEOUT = "timeout"

# The columns a plain turn's root span carries (see trace_logger.log_input), so a shadow trace
# lines up with ordinary unpersonalized traces.
_PLAIN_META = {
    "personalized": False,
    "profile_on": None,
    "instructions_on": None,
    "profile_revision": None,
    "notice_shown": False,
    "profile_injected": None,
    "prompt_versions": {},
    "profile_sections": None,
    "profile_chars": None,
    "instructions_present": None,
    "profile_last_update": None,
}


@dataclass(frozen=True)
class ShadowRequest:
    """One plain run: the question, the prompt, and the personalized turn's context with the
    Profile and Instructions taken out."""

    text: str
    core_prompt_id: str
    context: MessageContext
    pair_trace_id: str


def eligible(*, user_id: str, is_anonymous: bool, is_load_test: bool, personalized: bool) -> bool:
    """A shadow runs only on the production switch, for a signed-in user, on a personalized turn
    that is traced (not a load test, not a thread whose tracing is suppressed)."""
    if is_load_test or is_anonymous or not personalized:
        return False
    if getattr(settings, "PERSONALIZATION_ENABLED", False) is not True:
        return False
    if not user_id or user_id.startswith("anon:"):
        return False
    if not settings.BRAINTRUST_LOGGING_ENABLED:
        return False  # the comparison lives only in Braintrust: without it, the run is wasted
    from ..agent.tracing_guard import tracing_suppressed

    return not tracing_suppressed()


def sampled(key: str, rate: float) -> bool:
    """Whether this turn is in the sample. Deterministic in `key` (the turn's trace id), so a
    retry or a test gets the same answer."""
    if rate >= 1.0:
        return True
    if rate <= 0.0:
        return False
    bucket = int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:8], 16) / 0x1_0000_0000
    return bucket < rate


def plain_context(context: MessageContext, pair_trace_id: str) -> MessageContext:
    """The turn's context without personalization, read-only, with the shadow's trace metadata."""
    meta = dict(_PLAIN_META)
    meta.update({"plain_shadow": True, "pair_trace_id": pair_trace_id})
    return dataclasses.replace(
        context,
        profile_text=None,
        instructions_text=None,
        personalization_meta=meta,
        read_only=True,
    )


# ---- the pool ----------------------------------------------------------------------------------

_pool: ThreadPoolExecutor | None = None
_slots: threading.BoundedSemaphore | None = None  # running + waiting runs
_pool_lock = threading.Lock()
_idle = threading.Condition()
_pending = 0


def _get_pool() -> tuple[ThreadPoolExecutor, threading.BoundedSemaphore]:
    global _pool, _slots
    with _pool_lock:
        if _pool is None:
            cfg = config.get()
            _pool = ThreadPoolExecutor(
                max_workers=cfg.plain_shadow_workers, thread_name_prefix="plain-shadow"
            )
            _slots = threading.BoundedSemaphore(cfg.plain_shadow_workers + cfg.plain_shadow_queue)
        return _pool, _slots


def reset_pool() -> None:
    """Drop the pool so the next schedule builds one from the current config (for tests)."""
    global _pool, _slots
    with _pool_lock:
        pool, _pool, _slots = _pool, None, None
    if pool is not None:
        pool.shutdown(wait=True)


def wait_for_idle(timeout: float = 10.0) -> bool:
    """Block until every scheduled run has finished (for tests). False on timeout."""
    with _idle:
        return _idle.wait_for(lambda: _pending == 0, timeout)


def _done() -> None:
    global _pending
    with _idle:
        _pending -= 1
        _idle.notify_all()


def schedule(request: ShadowRequest) -> str | None:
    """Queue one plain run for a personalized turn and return what was recorded on its trace:
    None when the rate is 0 (off: nothing recorded), `not_sampled`, `dropped` or `scheduled`.
    Never waits for a slot and never raises; `not_sampled` and `dropped` are queued to Braintrust's
    background logger by `update_span` (no network call on this thread)."""
    global _pending
    try:
        rate = config.get().plain_shadow_rate
        if rate <= 0.0:
            return None
        if not sampled(request.pair_trace_id, rate):
            attach_to_turn(request.pair_trace_id, {"status": NOT_SAMPLED})
            return NOT_SAMPLED
        pool, slots = _get_pool()
        with _idle:
            _pending += (
                1  # before the slot, so wait_for_idle never sees a run about to start as idle
            )
        if not slots.acquire(blocking=False):
            _done()
            attach_to_turn(request.pair_trace_id, {"status": DROPPED})
            logger.info("Plain shadow dropped: the queue is full")
            return DROPPED
        try:
            # The Sefaria this request talks to, so both answers search the same site.
            pool.submit(_run, request, slots, request_sefaria_base_url())
        except Exception:
            slots.release()
            _done()
            raise
        return "scheduled"
    except Exception:
        logger.warning("Could not schedule the plain shadow", exc_info=True)
        return None


def _close_connections() -> None:
    try:
        from django.db import connections

        connections.close_all()
    except Exception:
        logger.warning("Could not close database connections", exc_info=True)


def _run_on(base_url: str | None, request: ShadowRequest) -> dict:
    use_sefaria_base_url(base_url)
    return run_shadow(request)


def _run(
    request: ShadowRequest, slots: threading.BoundedSemaphore, base_url: str | None = None
) -> None:
    try:
        _close_connections()  # a reused pool thread must not carry a stale connection in
        # A fresh, empty context: the shadow's `chat-agent` span is a new root trace whatever this
        # thread ran before, never a child of the personalized turn.
        outcome = contextvars.Context().run(_run_on, base_url, request)
        attach_to_turn(request.pair_trace_id, outcome)
        tracing.flush()
    except Exception:
        logger.warning("Plain shadow bookkeeping failed", exc_info=True)
    finally:
        try:
            _close_connections()
            slots.release()
        finally:
            _done()


def _take_daily_slot() -> bool:
    now = timezone.now()
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    limit = config.get().plain_shadow_per_day
    return quota.take_quotas(QUOTA_SCOPE, [(quota.ALL_KEY, day, limit)])


async def _send(agent, request: ShadowRequest, deadline: float):
    from ..agent import ConversationMessage

    return await agent.send_message(
        messages=[ConversationMessage(role="user", content=request.text)],
        core_prompt_id=request.core_prompt_id,
        on_progress=None,
        context=plain_context(request.context, request.pair_trace_id),
        # Checked between the turn's steps, in case a step holds the event loop past wait_for.
        should_cancel=lambda: time.monotonic() > deadline,
    )


def _agent():
    from ..agent import get_agent_service

    return get_agent_service(is_load_test=False)


def run_shadow(request: ShadowRequest) -> dict:
    """Run the plain answer on this thread and return what the personalized turn's trace keeps:
    status, the shadow's trace id, cost, latency, and an error class on failure."""
    from ..agent import TurnCancelled
    from ..pricing import init_cost_accumulator, reset_cost_accumulator

    started = time.monotonic()
    try:
        if not _take_daily_slot():
            return {"status": OVER_LIMIT}
        accumulator = init_cost_accumulator()  # guardrail and router costs of this run
        timeout = config.get().plain_shadow_timeout
        agent = _agent()
        started = time.monotonic()  # the timeout covers the agent run, not the quota check
        try:
            # Cancelling the run leaves the SDK client's `async with`, which stops its subprocess
            # (the same path as a user's Stop).
            response = asyncio.run(
                asyncio.wait_for(_send(agent, request, started + timeout), timeout)
            )
        except (TimeoutError, TurnCancelled):
            # The SDK's own spans in the shadow trace keep their cost; this is what is known here.
            return {
                "status": TIMEOUT,
                "latency_ms": _ms(started),
                "aux_cost_usd": round(accumulator.total, 6),
            }
        cost = (response.total_cost_usd or 0.0) + accumulator.total
        outcome = {
            "status": DONE,
            "trace_id": response.trace_id,
            "cost_usd": round(cost, 6),
            "latency_ms": _ms(started),
            "model": response.model,
            "refused": bool(getattr(response, "refused", False)),
        }
        _log_cost_on_shadow(response.trace_id, cost)
        return outcome
    except Exception as exc:
        logger.warning("Plain shadow failed", exc_info=True)
        return {"status": FAILED, "error": type(exc).__name__, "latency_ms": _ms(started)}
    finally:
        reset_cost_accumulator()


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _log_cost_on_shadow(trace_id: str | None, cost: float) -> None:
    """A completed run's whole cost (agent, guardrail, router) as a metric on the shadow's root
    span. The daily spend query in the README sums `estimated_cost()` over shadow traces instead, so
    timed-out and failed runs count too."""
    if not trace_id:
        return
    bt_logger = tracing.get_logger()
    if bt_logger is None:
        return
    try:
        bt_logger.update_span(id=trace_id, metrics={"plain_shadow_cost_usd": cost})
    except Exception:
        logger.warning("Could not log the plain shadow cost on %s", trace_id, exc_info=True)


def attach_to_turn(pair_trace_id: str | None, outcome: dict) -> None:
    """Merge the shadow's outcome into the personalized turn's trace (`plain_shadow`, plus
    `plain_shadow_trace_id` for a direct link)."""
    if not pair_trace_id:
        return
    bt_logger = tracing.get_logger()
    if bt_logger is None:
        return
    metadata = {"plain_shadow": outcome}
    if outcome.get("trace_id"):
        metadata["plain_shadow_trace_id"] = outcome["trace_id"]
    try:
        bt_logger.update_span(id=pair_trace_id, metadata=metadata)
    except Exception:
        logger.warning(
            "Could not attach the plain shadow to the turn trace %s", pair_trace_id, exc_info=True
        )
