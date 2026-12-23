"""A run whose report was checked but never accepted: what the person gets, however it ends."""

from decimal import Decimal

import pytest
from asgiref.sync import sync_to_async

from research.agent import ResearchAgent
from research.models import ResearchRun
from research.tests.worker_fixtures import (
    BIG,
    READ,
    finding,
    press_stop,
    queued,
    reload,
    submit,
    worker,
)

pytestmark = pytest.mark.django_db

S = ResearchRun.Status
END = {"end_turn": True}
# Every item cites a passage that was never opened: the check leaves nothing
NOTHING_HOLDS = submit(short_answer=[], findings=[finding(ref="Exodus 1:1")])


@pytest.fixture(autouse=True)
def review_is_required(monkeypatch):
    monkeypatch.setattr(ResearchAgent, "review_required", True)


def draft_shown(run) -> bool:
    report = reload(run).report
    return bool(report["findings"]) and report["title"] == "The evening Shema"


def test_a_stop_keeps_the_report_sent_before_the_review():
    run = queued()

    worker(research=[READ, submit(), press_stop(run), {"sleep": 20}]).run_once()

    done = reload(run)
    assert (done.status, done.stop_reason) == (S.STOPPED, "user")
    assert done.report["partial_reason"] == "stopped" and draft_shown(run)


def test_a_shutdown_gives_back_a_run_that_has_only_a_draft():
    run = queued()
    w = worker()
    stop = {"call": lambda: sync_to_async(w.shutdown)()}
    w.loop.script["research"] = [READ, submit(), stop, {"sleep": 20}]

    w.run_once()

    done = reload(run)
    assert (done.status, done.lease_owner, done.attempt) == (S.RUNNING, "", 0)
    assert done.report is None


@pytest.mark.parametrize(
    "fields, then, reason, partial_reason",
    [
        ({"limit_seconds": 1}, [{"sleep": 20}], "time_limit", "limit"),
        (
            {"limit_cost_usd": Decimal("1")},
            [{"text": "More.", "usage": BIG}],
            "cost_limit",
            "limit",
        ),
        ({}, [{"api_error": 529}], "error", "failed"),
        ({}, [END, END, END], "error", "failed"),
    ],
    ids=["time", "cost", "api-error", "ended-its-turn"],
)
def test_a_run_that_ends_with_only_a_draft_is_partial(fields, then, reason, partial_reason):
    run = queued(**fields)

    worker(research=[READ, submit(), *then]).run_once()

    done = reload(run)
    assert (done.status, done.stop_reason) == (S.PARTIAL, reason)
    assert (done.report["partial"], done.report["partial_reason"]) == (True, partial_reason)
    assert draft_shown(run)


def test_a_draft_with_nothing_left_in_it_is_not_held():
    run = queued(limit_seconds=1)
    w = worker(research=[READ, NOTHING_HOLDS, {"sleep": 20}])

    w.run_once()

    assert "kept" not in w.loop.replies[1][1].text
    done = reload(run)
    assert (done.status, done.stop_reason) == (S.PARTIAL, "time_limit")
