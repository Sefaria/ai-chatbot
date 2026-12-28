"""After a fallback the run is charged what each of the two models cost."""

from decimal import Decimal

import pytest

from research.loop.base import LoopResult, Usage
from research.loop.scripted import ScriptedLoop
from research.tests.worker_fixtures import library, queued, reload
from research.worker import Worker

pytestmark = pytest.mark.django_db


class Costs(ScriptedLoop):
    """The first model is counted at $3.50 and refuses; the second at $2.00."""

    reported = {}  # what each model's provider says its loop cost

    async def run(self, system, prompt, tools, limits, should_stop, on_usage, resume=None):
        first = "opus" in self.model
        await on_usage(self.model, self.model, Usage(350 if first else 200))
        ended = "refused" if first else "end_turn"
        return LoopResult("", ended, cost_usd=self.reported[self.model])


@pytest.mark.parametrize(
    "first, second, charged",
    [
        (4.00, 2.20, "6.20"),
        (4.00, None, "6.00"),
        (None, 2.20, "5.70"),
        (3.00, 2.20, "5.70"),  # less than was counted takes nothing back
        (None, None, "5.50"),
    ],
)
def test_a_fallback_keeps_both_reported_costs(monkeypatch, first, second, charged):
    monkeypatch.setattr("research.budget.compute_cost", lambda model, tokens, *_: tokens / 100)
    loop = Costs({}, "claude-sonnet-5-6")
    loop.reported = {"claude-opus-5-6": first, "claude-sonnet-5-6": second}
    run = queued(model="claude-opus-5-6", limit_cost_usd=Decimal("12"))

    Worker(loop, library).run_once()

    assert reload(run).cost_usd == Decimal(charged)
