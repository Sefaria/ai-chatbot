"""Braintrust tracing for Profile jobs: the logger, the hashed user id and the job metadata.

Job traces carry counts, codes, cost and a hash of the user id, never Profile or prompt text. Profile
edits are the exception: when PERSONALIZATION_EDIT_BRAINTRUST_PROJECT names a project, each edit is
traced there with its text (`log_edit`). Every helper here swallows its own errors: tracing never
fails a job, an edit or a turn.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading

from django.conf import settings

logger = logging.getLogger(__name__)

_logger = None
_edit_loggers: dict = {}
_edit_loggers_lock = threading.Lock()

# Profile edits ("Update profile" on the settings page) go to their own Braintrust project, and only
# when this names one. Unlike the job traces, they carry the learner's request and Profile text.
EDIT_PROJECT_ENV = "PERSONALIZATION_EDIT_BRAINTRUST_PROJECT"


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


def job_metadata(result, timing: dict | None = None) -> dict:
    """What a job span and the turn's trace keep of a run: ids, codes, cost and timings, no text."""
    return {
        "run_id": getattr(result, "run_id", None),
        "status": run_status(result),
        "reason": getattr(result, "reason", None),
        "cost_usd": getattr(result, "cost_usd", None),
        **(timing or {}),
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


def end_job_span(span, result, timing: dict | None = None) -> None:
    if span is None:
        return
    try:
        span.log(metadata=job_metadata(result, timing))
        span.end()
    except Exception:
        logger.debug("Could not close the personalization job span", exc_info=True)


def attach_to_turn(trace_id: str | None, result, timing: dict | None = None) -> None:
    """Add the result of the run a turn triggered to that turn's trace (`profile_update`)."""
    if not trace_id:
        return
    bt_logger = get_logger()
    if bt_logger is None:
        return
    try:
        bt_logger.update_span(
            id=trace_id, metadata={"profile_update": job_metadata(result, timing)}
        )
    except Exception:
        logger.debug("Could not attach the profile update to the turn trace", exc_info=True)


def get_edit_logger():
    """The Braintrust logger for Profile edits' own project, or None: off unless
    PERSONALIZATION_EDIT_BRAINTRUST_PROJECT names a project, Braintrust logging is on and a key is set.
    It never becomes the current logger, so chat traces keep their project."""
    try:
        project = os.environ.get(EDIT_PROJECT_ENV, "").strip()
        if not project or not getattr(settings, "BRAINTRUST_LOGGING_ENABLED", False):
            return None
        with _edit_loggers_lock:
            if project not in _edit_loggers:
                import braintrust

                from chat.V2.utils import get_braintrust_config

                api_key = get_braintrust_config().api_key
                if not api_key:
                    return None
                _edit_loggers[project] = braintrust.init_logger(
                    project=project, api_key=api_key, set_current=False
                )
            return _edit_loggers[project]
    except Exception:
        logger.debug("Could not initialise the Profile edit logger", exc_info=True)
        return None


def _redacted(reason_code: str) -> bool:
    """Text stays out of a trace when the never-store checks refused the edit, or when it ended in an
    error, since the checks may not have finished."""
    return reason_code.startswith(("never_store", "error:"))


def log_edit(user_id: str, rec: dict, status: str, reason_code: str | None, reason: str) -> None:
    """One trace per Profile edit in the edit project: the request, the Profile before and after,
    the model's reply, the outcome and the cost. A redacted edit (`_redacted`) keeps only its codes,
    cost and the hashed user id. Never raises."""
    try:
        bt_logger = get_edit_logger()
        if bt_logger is None:
            return
        hide = _redacted(reason_code or "")
        usage = rec.get("usage")
        cost = getattr(usage, "cost_usd", None)

        def text(key, default=""):
            return None if hide else rec.get(key, default)

        bt_logger.log(
            input={"request": text("request", None), "profile_before": text("profile_before")},
            output={
                "status": status,
                "reason": None if hide else reason,
                "profile_after": text("profile_after"),
                "model_reply": text("model_reply", None),
            },
            metadata={
                "user": user_hash(user_id),
                "reason_code": reason_code,
                "model": getattr(usage, "model", None),
                "input_tokens": getattr(usage, "input_tokens", None),
                "output_tokens": getattr(usage, "output_tokens", None),
                "cost_usd": round(cost, 6) if cost is not None else None,
            },
        )
    except Exception:
        logger.debug("Could not log the Profile edit", exc_info=True)
