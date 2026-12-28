"""Wallet runs through the worker: which worker takes them and how they end, on Postgres."""

import logging
from datetime import timedelta
from unittest.mock import patch

import pytest
from asgiref.sync import sync_to_async
from django.core.management import call_command
from django.utils import timezone

from chat.models import ChatMessage
from research import limits, record, states
from research.models import ResearchRelayTurn, ResearchRun, ResearchTrace, ResearchWorker
from research.tests.test_relay import Page, said, with_page
from research.tests.worker_fixtures import (
    FIND,
    NOTE,
    PLAN,
    READ,
    library,
    new_run,
    queued,
    reload,
    submit,
    worker,
)
from research.trace import traced
from research.worker import Worker

pytestmark = pytest.mark.django_db
S = ResearchRun.Status


@pytest.fixture(autouse=True)
def wallet_on(research_on):
    research_on.DEEP_RESEARCH_WALLET = "staff"
    research_on.DEEP_RESEARCH_POLL_SECONDS = 0.01
    return research_on


class NoKey:
    """A model loop on Sefaria's key, which a wallet run's research must never touch."""

    model = "claude-sonnet-4-6"

    def with_model(self, model):
        raise AssertionError("a model on our key was asked for")

    async def run(self, *args, **kwargs):
        raise AssertionError("a model on our key was run")


def wallet_worker() -> Worker:
    return Worker(NoKey(), library, wallet=True)


def wallet_run(**fields) -> ResearchRun:
    """A run as a wallet start leaves it."""
    return queued(provider="wallet", account="Claude", page_seen_at=timezone.now(), **fields)


def work(w: Worker, run, *answers) -> Page:
    """One claim of `w`, with a pretend page that answers the turns of `run`."""
    page = Page(run, *answers)
    claimed = w.claim()  # as run_once does; the page cannot answer from inside it
    assert claimed and claimed.pk == run.pk
    with_page(page, w.process(claimed))
    return page


def interrupted(run) -> Page:
    """The worker is shut down while the page holds the second turn, after a read and a note."""
    first = wallet_worker()

    async def shut_down(turn):
        first.shutdown()

    return work(first, run, said(FIND, READ, NOTE), shut_down)


def test_normal_worker_leaves_wallet_runs():
    run = wallet_run()

    assert not worker().run_once()

    assert reload(run).status == S.QUEUED
    assert limits.worker_available() and not limits.worker_available("wallet")


def test_wallet_worker_leaves_normal_runs():
    planning = new_run()
    normal = queued()
    w = wallet_worker()

    assert not w.run_once()

    assert (reload(planning).status, reload(normal).status) == (S.PLANNING, S.QUEUED)
    assert limits.worker_available("wallet") and not limits.worker_available()


@pytest.mark.parametrize("when", ["queued", "running", "stopping"])
def test_setting_turned_off_ends_runs(wallet_on, when):
    run = wallet_run()
    if when != "queued":
        interrupted(run)
        ResearchRun.objects.filter(pk=run.pk).update(lease_owner="", lease_expires_at=None)
    if when == "stopping":
        states.stop(run.pk)
    wallet_on.DEEP_RESEARCH_WALLET = "off"

    assert Worker(NoKey(), library).run_once()

    ended = reload(run)
    expected = {
        "queued": (S.FAILED, "wallet_error"),
        "running": (S.PARTIAL, "wallet_error"),
        "stopping": (S.STOPPED, "user"),
    }
    assert (ended.status, ended.stop_reason) == expected[when]
    if when == "running":
        assert ended.report["partial_reason"] == "failed" and ended.report["sources"]
    assert not ResearchRelayTurn.objects.exists()


def test_no_call_on_our_key():
    run = wallet_run(model="claude-opus-5-5")  # a start clears it; even so, it is not used

    page = work(wallet_worker(), run, said(FIND, READ), said(NOTE), said(submit()))

    done = reload(run)
    assert (done.status, done.stop_reason) == (S.DONE, "")
    assert len(page.turns) == 3 and done.report["findings"]
    assert done.cost_usd == 0 and done.model_fallback_from == ""
    message = ChatMessage.objects.get(message_id=done.report_message_id)
    assert message.model_name == ""
    assert not ResearchRelayTurn.objects.exists()


def test_restart_mid_turn():
    run = wallet_run()
    first = interrupted(run)
    given_back = reload(run)
    assert (given_back.status, given_back.lease_owner, given_back.attempt) == (S.RUNNING, "", 0)

    second = work(wallet_worker(), run, said(submit()))

    start = second.turns[0]
    assert start.conversation != first.turns[0].conversation
    assert [m["role"] for m in start.messages_added] == ["system", "user"]
    task = start.messages_added[1]["content"]
    assert "Berakhot 2a" in task and "A noted finding." in task
    assert reload(run).status == S.DONE


def test_nothing_recorded(recording, braintrust):
    run = wallet_run()

    work(wallet_worker(), run, said(FIND, READ), said(submit()))
    record.sweep()

    assert reload(run).status == S.DONE
    assert not braintrust.events and not ResearchTrace.objects.exists()
    # Not even a run that still carries the mark is watched
    run.trace, loop = record.PENDING, NoKey()
    assert traced(loop, run, "research") is loop


def test_partial_report_when_page_gone(wallet_on):
    # the time limit counts from the start too, and is not what is tested
    run = wallet_run(limit_seconds=3600)
    wait = timedelta(seconds=wallet_on.DEEP_RESEARCH_WALLET_PAGE_WAIT_SECONDS)

    async def close_the_tab(turn):
        long_ago = timezone.now() - wait
        rows = ResearchRun.objects.filter(pk=run.pk)
        await sync_to_async(rows.update)(page_seen_at=long_ago, started_at=long_ago)

    work(wallet_worker(), run, said(FIND, READ, NOTE), close_the_tab)

    ended = reload(run)
    assert (ended.status, ended.stop_reason) == (S.PARTIAL, "page_gone")
    assert ended.report["partial_reason"] == "failed" and ended.report["findings"]
    assert not ResearchRelayTurn.objects.exists()


@pytest.mark.parametrize(
    "code,reason,why",
    [("account_limit", "wallet_limit", "limit"), ("account_no_credit", "wallet_error", "failed")],
)
def test_the_wallets_error_ends_the_run(code, reason, why):
    read_first = wallet_run()

    work(wallet_worker(), read_first, said(FIND, READ), {"error": {"code": code}})
    nothing_read = wallet_run(plan=PLAN)
    work(wallet_worker(), nothing_read, {"error": {"code": code}})

    ended = reload(read_first)
    assert (ended.status, ended.stop_reason) == (S.PARTIAL, reason)
    assert ended.report["partial_reason"] == why
    empty = reload(nothing_read)
    assert (empty.status, empty.stop_reason, empty.report) == (S.FAILED, reason, None)


def test_the_wallet_option_needs_no_model_of_ours(wallet_on):
    wallet_on.DEEP_RESEARCH_EFFORT = "none at all"
    seen = []

    def run_forever(self):
        seen.append((self.wallet, self.loop))

    with (
        patch.object(Worker, "run_forever", run_forever),
        patch("research.management.commands.run_research_worker.make_loop") as make_loop,
        patch("research.management.commands.run_research_worker.signal.signal"),
        # The command quiets the HTTP client's log, which would stay so for later tests
        patch.object(logging.getLogger("httpx"), "setLevel"),
    ):
        call_command("run_research_worker", "--wallet")

    assert seen == [(True, None)] and not make_loop.called
    assert not ResearchWorker.objects.exists()


def test_wallet_worker_sends_no_records():
    """The normal worker sends them; two senders would send each run twice."""
    with patch("research.worker.record.sweep") as sweep:
        one = wallet_worker()
        one.record_in_background()
        assert one.recorder is None
        normal = worker()
        normal.record_in_background()
        normal.recorder.join(5)
    assert sweep.call_count == 1
