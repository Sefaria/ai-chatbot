"""Braintrust tracing for Profile jobs: the logger, the hashed user id and the job metadata.

Traces carry counts, codes, cost and a hash of the user id, never Profile or prompt text. Every
helper here swallows its own errors: tracing never fails a job or a turn.
"""

from __future__ import annotations

import hashlib
import logging

from django.conf import settings

logger = logging.getLogger(__name__)

_logger = None


def user_hash(user_id: str) -> str:
    """The id that logs and traces carry instead of the user id (as the settings audit line)."""
    return hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:16]


def get_logger():
    """The process's Braintrust logger: the one a chat request already initialised, else one made
    here from the same config as chat requests (`get_braintrust_config`). None when Braintrust
    logging is off or no API key is set."""
    global _logger
    if not settings.BRAINTRUST_LOGGING_ENABLED:
        return None
    try:
        import braintrust

        from chat.V2.utils import get_braintrust_config

        current = braintrust.current_logger()
        if current is not None:
            return current
        if _logger is None:
            config = get_braintrust_config()
            if not config.api_key:
                return None
            _logger = braintrust.init_logger(project=config.project, api_key=config.api_key)
        return _logger
    except Exception:
        logger.debug("Could not initialise the Braintrust logger", exc_info=True)
        return None


def flush() -> None:
    try:
        import braintrust

        braintrust.flush()
    except Exception:
        logger.debug("Could not flush Braintrust", exc_info=True)


def run_status(result) -> str:
    """The status a run row shows: a quota refusal is `over_limit`; no result is `error`."""
    status = getattr(result, "status", None) or "error"
    return "over_limit" if status == "quota" else status


def job_metadata(result) -> dict:
    """What a job span and the turn's trace keep of a run: ids, codes and cost, no text."""
    return {
        "run_id": getattr(result, "run_id", None),
        "status": run_status(result),
        "reason": getattr(result, "reason", None),
        "cost_usd": getattr(result, "cost_usd", None),
    }


def start_job_span(parent, user_id: str, trigger: str):
    """A child span of `parent` (a logger or a span) for one job run, or None."""
    if parent is None:
        return None
    try:
        return parent.start_span(
            name="personalization-job",
            metadata={"trigger": trigger, "user": user_hash(user_id)},
        )
    except Exception:
        logger.debug("Could not open the personalization job span", exc_info=True)
        return None


def end_job_span(span, result) -> None:
    if span is None:
        return
    try:
        span.log(metadata=job_metadata(result))
        span.end()
    except Exception:
        logger.debug("Could not close the personalization job span", exc_info=True)


def attach_to_turn(trace_id: str | None, result) -> None:
    """Add the result of the run a turn triggered to that turn's trace (`profile_update`)."""
    if not trace_id:
        return
    bt_logger = get_logger()
    if bt_logger is None:
        return
    try:
        bt_logger.update_span(id=trace_id, metadata={"profile_update": job_metadata(result)})
    except Exception:
        logger.debug("Could not attach the profile update to the turn trace", exc_info=True)
