"""
The only place that changes a research run's status.

Every move is checked against MOVES under a row lock. Once a stop was accepted, any later
result is recorded as stopped.
"""

import logging

from django.db import transaction
from django.utils import timezone

from .models import ResearchRun

logger = logging.getLogger("chat.research")

S = ResearchRun.Status

MOVES = {
    S.PLANNING: {S.NEEDS_ANSWER, S.PLAN_READY, S.FAILED, S.CANCELLED},
    S.NEEDS_ANSWER: {S.PLANNING, S.CANCELLED, S.EXPIRED},
    S.PLAN_READY: {S.QUEUED, S.CANCELLED, S.EXPIRED},
    S.QUEUED: {S.RUNNING, S.CANCELLED, S.FAILED},
    S.RUNNING: {S.DONE, S.PARTIAL, S.FAILED, S.STOPPING},
    S.STOPPING: {S.STOPPED},
}


class WrongState(Exception):
    """The run's current status does not allow this move."""


def _locked(run_id) -> ResearchRun:
    return ResearchRun.objects.select_for_update().get(pk=run_id)


@transaction.atomic
def move(run_id, to: str, **fields) -> ResearchRun:
    """Move a run to status `to`, saving `fields` with it."""
    run = _locked(run_id)
    if run.status == S.STOPPING and to in (S.DONE, S.PARTIAL, S.FAILED):
        to = S.STOPPED
        fields["stop_reason"] = "user"
    if to not in MOVES.get(run.status, ()):
        raise WrongState(f"{run.status} -> {to}")

    previous, run.status = run.status, to
    for name, value in fields.items():
        setattr(run, name, value)
    now = timezone.now()
    if to == S.RUNNING:
        run.started_at = run.started_at or now
    if to not in ResearchRun.UNFINISHED:
        run.finished_at = now
        run.lease_owner = ""
        run.lease_expires_at = None
    run.save()
    logger.info("research run=%s %s -> %s reason=%s", run.id, previous, to, run.stop_reason)
    return run


@transaction.atomic
def stop(run_id) -> ResearchRun:
    """The person pressed Stop (or Cancel). Repeating it changes nothing."""
    run = _locked(run_id)
    if run.status in (S.STOPPING, S.STOPPED, S.CANCELLED):
        return run
    to = S.STOPPING if run.status == S.RUNNING else S.CANCELLED
    return move(run_id, to, stop_requested=True, stop_reason="user")


# Everything a run holds about what was asked and found.
_CONTENT = {
    "question": "",
    "clarification": "",
    "answer": "",
    "plan": [],
    "plan_report": "",
    "plan_proposed": [],
    "checks": [],
    "title": "",
    "notes": [],
    "report": None,
    "report_message_id": "",
}


@transaction.atomic
def discard(run_id) -> None:
    """The conversation was deleted: end the run and delete what it holds.

    The row stays, empty, because the daily limits count it and its cost; purge_research
    removes it later. This is the one end that MOVES does not list.
    """
    run = _locked(run_id)
    run.events.all().delete()
    run.sources.all().delete()
    run.trace_rows.all().delete()
    if run.status in ResearchRun.UNFINISHED:
        logger.info("research run=%s %s -> cancelled, deleted", run.id, run.status)
        run.status, run.finished_at = S.CANCELLED, timezone.now()
        run.lease_owner, run.lease_expires_at = "", None
        run.stop_requested, run.stop_reason = True, "user"
    if run.trace:
        run.trace = "delete"  # record.DELETE: take back what was sent of it
    for name, value in _CONTENT.items():
        setattr(run, name, value)
    run.save()
