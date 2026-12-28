"""
Daily and concurrency limits, counted in Postgres because several pods and the worker
share them. The numbers are the DEEP_RESEARCH_* settings.

A check and the write that relies on it go in one transaction, after lock().
"""

import math
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import connection
from django.db.models import F, Sum
from django.db.models.functions import Greatest
from django.utils import timezone

from .models import ResearchRun, ResearchWorker

# Any fixed number; it only has to differ from other advisory locks on this database.
_LOCK_KEY = 0x52455345

S = ResearchRun.Status
# Runs that are spending money or about to. A run waiting for the person holds no slot.
ACTIVE = (S.PLANNING, S.QUEUED, S.RUNNING, S.STOPPING)


class LimitReached(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def lock() -> None:
    """Serialise limit checks until the current transaction ends."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_LOCK_KEY])


def _today():
    return timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)


def runs_left(owner_ids: list[str]) -> int:
    used = (
        ResearchRun.objects.filter(user_id__in=owner_ids, created_at__gte=_today())
        # A run that failed on our side before reading anything does not count.
        .exclude(status=S.FAILED, sources_read=0)
        .count()
    )
    return max(settings.DEEP_RESEARCH_RUNS_PER_USER_PER_DAY - used, 0)


def check_user_limit(owner_ids: list[str]) -> None:
    if not runs_left(owner_ids):
        raise LimitReached("daily_limit")


def check_capacity(cost_limit: Decimal, run_id=None, wallet: bool = False) -> None:
    """Refuse when another run would pass the runs-at-once or the site's daily dollar limit.

    `run_id` is an existing run being made active again; `cost_limit` is its own limit.
    A `wallet` run is paid by the person's account: it counts in the limit of wallet runs at
    once and in no other.
    """
    if wallet:
        running = ResearchRun.objects.exclude(pk=run_id).filter(
            status__in=ACTIVE, provider=ResearchRun.WALLET
        )
        if running.count() >= settings.DEEP_RESEARCH_WALLET_MAX_ACTIVE_RUNS:
            raise LimitReached("busy")
        return
    others = ResearchRun.objects.exclude(pk=run_id).exclude(provider=ResearchRun.WALLET)
    active = others.filter(status__in=ACTIVE)
    if active.count() >= settings.DEEP_RESEARCH_MAX_ACTIVE_RUNS:
        raise LimitReached("busy")

    spent = ResearchRun.objects.filter(created_at__gte=_today()).aggregate(n=Sum("cost_usd"))["n"]
    reserved = active.aggregate(n=Sum(Greatest(F("limit_cost_usd") - F("cost_usd"), Decimal(0))))
    own_spent = ResearchRun.objects.filter(pk=run_id).values_list("cost_usd", flat=True).first()
    wanted = max(cost_limit - (own_spent or 0), 0)
    if (spent or 0) + (reserved["n"] or 0) + wanted > settings.DEEP_RESEARCH_SITE_COST_PER_DAY_USD:
        raise LimitReached("busy")


def minutes_range(limit_seconds: int) -> list[int]:
    """The usual duration, shown with a plan and behind the progress bar. The run's limit is a
    safety net far above it, and only caps it."""
    longest = math.ceil(limit_seconds / 60)
    return [min(minutes, longest) for minutes in settings.DEEP_RESEARCH_USUAL_MINUTES]


def _live_workers():
    since = timezone.now() - timedelta(seconds=settings.DEEP_RESEARCH_WORKER_STALE_SECONDS)
    return ResearchWorker.objects.filter(seen_at__gt=since)


def worker_available(kind: str = "") -> bool:
    """Whether a worker of this kind is live: "" for normal runs, ResearchRun.WALLET."""
    return _live_workers().filter(kind=kind).exists()


def page_gone(run_id) -> bool:
    """Whether the page of a running wallet run was quiet for too long to wait any more.
    A page not heard from since the run started is given the same time from the start."""
    row = ResearchRun.objects.filter(pk=run_id).values_list("page_seen_at", "started_at").first()
    seen = max(filter(None, row or ()), default=None)
    wait = timedelta(seconds=settings.DEEP_RESEARCH_WALLET_PAGE_WAIT_SECONDS)
    return seen is None or timezone.now() - seen >= wait


def meaning_check() -> str:
    """The last check a live worker made of search by meaning; "" when there is none."""
    checked = _live_workers().exclude(meaning_check="").order_by("-meaning_checked_at")
    return checked.values_list("meaning_check", flat=True).first() or ""
