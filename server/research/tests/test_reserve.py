"""The money kept for the report grows with what the research's conversation holds: after the
prompt cache expired, writing the report costs all of it again at the cache-write price."""

from decimal import Decimal

import pytest
from asgiref.sync import async_to_sync

from research.budget import Budget
from research.loop.base import Usage
from research.models import ResearchRun
from research.tests.helpers import make_run
from research.tests.worker_fixtures import FIND, READ, queued, reload, submit, worker

pytestmark = pytest.mark.django_db
OPUS, SONNET = "claude-opus-5-6", "claude-sonnet-5-6"


@pytest.fixture(autouse=True)
def real_reserve(research_on):
    research_on.DEEP_RESEARCH_REPORT_RESERVE_USD = Decimal("3")


def holding(tokens: int) -> Usage:
    """A turn whose context holds so many tokens, nearly all read from the cache."""
    return Usage(2_000, 1_000, 8_000, tokens - 10_000)


def budget(limit="12") -> Budget:
    return Budget(make_run(limit_cost_usd=Decimal(limit)))


def turn(of: Budget, message_id: str, usage: Usage, model: str = OPUS) -> Decimal:
    async_to_sync(of.on_usage)(message_id, model, usage)
    return of.reserve_usd


def test_with_no_turn_yet_the_setting_alone_is_kept():
    assert budget().reserve_usd == Decimal("3")


@pytest.mark.parametrize(
    "model, tokens, kept",
    [
        (OPUS, 100_000, "3"),
        (OPUS, 400_000, "3.5"),
        (OPUS, 850_000, "5.75"),
        (SONNET, 100_000, "3"),
        (SONNET, 400_000, "3"),
        (SONNET, 850_000, "3.625"),
    ],
)
def test_what_is_kept_grows_with_the_context_and_the_price(model, tokens, kept):
    assert turn(budget(), "m1", holding(tokens), model) == Decimal(kept)


def test_the_newest_message_decides():
    of = budget()
    assert turn(of, "m1", holding(850_000)) == Decimal("5.75")
    # The conversation was shortened, or another model took over
    assert turn(of, "m2", holding(100_000)) == Decimal("3")
    # A late report of an older message says nothing of the context now
    assert turn(of, "m1", holding(850_000)) == Decimal("3")


def test_a_message_reported_again_as_it_grows_is_followed():
    of = budget()
    turn(of, "m1", Usage(2_000, 0, 0, 0))
    assert turn(of, "m1", holding(850_000)) == Decimal("5.75")


@pytest.mark.parametrize("limit, kept", [("2", "1"), ("8", "4")])
def test_no_more_than_half_of_a_small_limit_is_kept(limit, kept):
    assert turn(budget(limit), "m1", holding(850_000)) == Decimal(kept)


def test_research_is_refused_in_time_and_the_report_is_still_handed_in():
    """Two turns of 4 dollars leave 4 of 12: more than the setting, less than the report of so
    long a research may cost."""
    long = {"model": OPUS, "usage": {"cache_creation_tokens": 800_000}}
    run = queued(limit_cost_usd=Decimal("12"))

    worker(research=[{**READ, **long}, {**FIND, **long}, {**submit(), "model": OPUS}]).run_once()

    done = reload(run)
    assert (done.status, done.stop_reason, done.tool_calls) == (
        ResearchRun.Status.PARTIAL,
        "cost_limit",
        1,
    )
    assert done.report["findings"]
    assert done.cost_usd < Decimal("12")
