from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from research import limits
from research.models import ResearchRun, ResearchWorker
from research.tests.helpers import OTHER_ID, STAFF_ID, make_run

pytestmark = pytest.mark.django_db

OWNER = [f"user-{STAFF_ID}", STAFF_ID]


@pytest.fixture(autouse=True)
def small_limits(settings):
    settings.DEEP_RESEARCH_RUNS_PER_USER_PER_DAY = 3
    settings.DEEP_RESEARCH_MAX_ACTIVE_RUNS = 2
    settings.DEEP_RESEARCH_MAX_COST_USD = Decimal("2")
    settings.DEEP_RESEARCH_SITE_COST_PER_DAY_USD = Decimal("10")


def test_defaults():
    from chatbot_server import settings as base

    assert base.DEEP_RESEARCH_MODE == "off"
    assert base.DEEP_RESEARCH_STAFF_USER_IDS == []
    assert base.DEEP_RESEARCH_MAX_SECONDS == 5400
    assert base.DEEP_RESEARCH_MAX_TOOL_CALLS == 600
    assert base.DEEP_RESEARCH_MAX_COST_USD == 12
    assert base.DEEP_RESEARCH_RUNS_PER_USER_PER_DAY == 10
    assert base.DEEP_RESEARCH_SITE_COST_PER_DAY_USD == 90
    assert base.DEEP_RESEARCH_MAX_ACTIVE_RUNS == 2


def test_runs_left_counts_today_and_this_user_only():
    make_run(status="done")
    make_run(status="cancelled")
    make_run(user=OTHER_ID, status="done")
    old = make_run(status="done")
    ResearchRun.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=1))

    assert limits.runs_left(OWNER) == 1
    limits.check_user_limit(OWNER)


def test_daily_limit():
    for _ in range(3):
        make_run(status="done")

    assert limits.runs_left(OWNER) == 0
    with pytest.raises(limits.LimitReached) as error:
        limits.check_user_limit(OWNER)
    assert error.value.code == "daily_limit"


def test_a_failure_before_reading_anything_does_not_count():
    make_run(status="failed", sources_read=0)
    make_run(status="failed", sources_read=2)

    assert limits.runs_left(OWNER) == 2


@pytest.mark.parametrize("status", ["planning", "queued", "running", "stopping"])
def test_runs_at_once(status):
    make_run(status=status)
    limits.check_capacity(Decimal("2"))
    make_run(status=status)

    with pytest.raises(limits.LimitReached) as error:
        limits.check_capacity(Decimal("2"))
    assert error.value.code == "busy"


@pytest.mark.parametrize("status", ["needs_answer", "plan_ready", "done"])
def test_waiting_and_finished_runs_do_not_hold_a_slot(status):
    make_run(status=status)
    make_run(status=status)

    limits.check_capacity(Decimal("2"))


def test_site_cost_counts_spent_plus_reserved():
    make_run(status="done", cost_usd=Decimal("6"))
    make_run(status="running", cost_usd=Decimal("0.5"))  # 0.5 spent, 1.5 reserved

    limits.check_capacity(Decimal("2"))  # 6 + 0.5 + 1.5 + 2 = 10
    with pytest.raises(limits.LimitReached) as error:
        limits.check_capacity(Decimal("2.01"))
    assert error.value.code == "busy"


def test_a_run_being_resumed_is_not_counted_twice():
    run = make_run(status="queued", cost_usd=Decimal("1"))
    make_run(status="done", cost_usd=Decimal("7"))

    limits.check_capacity(Decimal("2"), run_id=run.id)  # 1 + 7 + 1 still to spend


def test_worker_available():
    assert limits.worker_available() is False
    worker = ResearchWorker.objects.create(worker_id="w1", seen_at=timezone.now())
    assert limits.worker_available() is True
    worker.seen_at = timezone.now() - timedelta(seconds=61)
    worker.save()
    assert limits.worker_available() is False
