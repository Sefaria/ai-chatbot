"""
What one run may still spend: dollars, seconds and tool calls, all enforced here.

Cost and tool calls are written to the run as they happen, so they hold through a stop, a
timeout or a crash. Research stops short of each limit, keeping a reserve for the report; the
reserve of money grows with what the research's conversation holds.

A wallet run is paid by the person's account: TokenBudget counts its tokens, and no dollars.
"""

from decimal import Decimal

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db.models import F
from django.utils import timezone

from chat.V2.pricing import compute_cost

from . import states
from .loop.base import Usage
from .models import ResearchRun

# Kept for the report's own words and one correction of it, beside reading the conversation
# once more.
REPORT_USD = Decimal("1.5")


class UnknownModel(Exception):
    """A model with no price would cost nothing on paper, so it may not be used."""


def price(model: str, usage: Usage) -> Decimal:
    cost = compute_cost(
        model,
        usage.input_tokens,
        usage.output_tokens,
        usage.cache_creation_tokens,
        usage.cache_read_tokens,
    )
    if cost is None:
        raise UnknownModel(model)
    return Decimal(str(round(cost, 6)))


class Budget:
    """One per stage of a run: what it had spent before, plus each message of this stage's
    model loop, or of both loops after a fallback."""

    def __init__(self, run: ResearchRun):
        self.run = run
        self._before = Decimal(run.cost_usd)
        self._messages: dict[str, Decimal] = {}
        self._saved = Decimal(0)  # of this loop's cost, what is already on the run
        self._tokens_before = dict(run.usage or {})
        self._usage: dict[str, Usage] = {}
        self._reconciled = Decimal(0)  # of this stage's cost, what earlier loops account for
        self._newest = ""  # the id of the newest message
        self._context: tuple[str, int] | None = None  # its model, and the tokens it was sent

    @property
    def spent(self) -> Decimal:
        return self._before + sum(self._messages.values(), Decimal(0))

    @property
    def remaining(self) -> Decimal:
        return max(self.run.limit_cost_usd - self.spent, Decimal(0))

    async def on_usage(self, message_id: str, model: str, usage: Usage) -> None:
        if usage == Usage():  # the CLI's own notices carry no tokens and no real model
            return
        cost = price(model, usage)
        if message_id not in self._messages:
            self._newest = message_id
        if message_id == self._newest:
            sent = usage.input_tokens + usage.cache_read_tokens + usage.cache_creation_tokens
            self._context = (model, sent)
        if cost >= self._messages.get(message_id, Decimal(0)):
            self._usage[message_id] = usage
        self._messages[message_id] = max(cost, self._messages.get(message_id, Decimal(0)))
        await self._save()

    async def reconcile(self, reported_usd: float | None) -> None:
        """Charge what the provider says a loop cost, when that is more than was counted for
        it. Called as each loop ends, also with no figure: what comes next is another loop's."""
        counted = sum(self._messages.values(), Decimal(0)) - self._reconciled
        if reported_usd is not None:
            if (extra := Decimal(str(round(reported_usd, 6))) - counted) > 0:
                self._messages[f"reported-{len(self._messages)}"] = extra
                await self._save()
        self._reconciled = sum(self._messages.values(), Decimal(0))

    def _tokens(self) -> dict:
        kinds = {
            "input": "input_tokens",
            "output": "output_tokens",
            "cache_write": "cache_creation_tokens",
            "cache_read": "cache_read_tokens",
        }
        return {
            kind: self._tokens_before.get(kind, 0)
            + sum(getattr(u, n) for u in self._usage.values())
            for kind, n in kinds.items()
        }

    async def _save(self) -> None:
        self.run.cost_usd = self.spent
        # Added, not written over: the web request charges its guardrail calls to the same run
        more = self.spent - self._before - self._saved
        self._saved += more
        self.run.usage = self._tokens()  # only the worker counts tokens
        rows = ResearchRun.objects.filter(pk=self.run.pk)
        try:
            await sync_to_async(rows.update)(cost_usd=F("cost_usd") + more, usage=self.run.usage)
        except Exception:
            self._saved -= more
            raise

    def _seconds_left(self) -> float:
        if not self.run.started_at:
            return float(self.run.limit_seconds)
        return self.run.limit_seconds - (timezone.now() - self.run.started_at).total_seconds()

    def _reserve_seconds(self) -> float:
        return min(settings.DEEP_RESEARCH_REPORT_RESERVE_SECONDS, self.run.limit_seconds / 2)

    def time_for(self, seconds: float) -> bool:
        """Whether research has this long left, beside what is kept for the report."""
        return self._seconds_left() - self._reserve_seconds() > seconds

    @property
    def reserve_usd(self) -> Decimal:
        """The money kept for the report. After the prompt cache expired, writing it costs the
        whole conversation again at the cache-write price, so a long research keeps more than
        the setting. Never more than half the limit, so that a small one still does research."""
        reserve = settings.DEEP_RESEARCH_REPORT_RESERVE_USD
        if self._context:
            model, tokens = self._context
            if (again := compute_cost(model, 0, 0, tokens, 0)) is not None:
                reserve = max(reserve, Decimal(str(round(again, 6))) + REPORT_USD)
        return min(reserve, self.run.limit_cost_usd / 2)

    def exceeded(self) -> str | None:
        """A limit that ends the run now."""
        if self._seconds_left() <= 0:
            return "time_limit"
        if self.spent >= self.run.limit_cost_usd:
            return "cost_limit"
        return None

    def refusal(self) -> str | None:
        """Why no more research may be done, though the report may still be written."""
        if self.run.tool_calls >= self.run.limit_tool_calls:
            return "tool_limit"
        if self._seconds_left() <= self._reserve_seconds():
            return "time_limit"
        if self.remaining <= self.reserve_usd:
            return "cost_limit"
        return None

    async def take_tool_call(self) -> str | None:
        """Count a tool call before it is made; the reason when it may not be."""
        if reason := self.refusal():
            return reason
        self.run.tool_calls += 1
        rows = ResearchRun.objects.filter(pk=self.run.pk)
        await sync_to_async(rows.update)(tool_calls=self.run.tool_calls)
        return None


class TokenBudget(Budget):
    """The budget of a wallet run: tokens in place of dollars. The model has no price here,
    and the run's cost stays what the plan and the content filter cost."""

    def __init__(self, run: ResearchRun):
        super().__init__(run)
        self.full = False  # the conversation reached its size limit: no more research
        self._sent = 0  # tokens of the newest turn's input, which the report sends again

    @property
    def tokens(self) -> int:
        """Of the whole run: input, the cached part included, and output."""
        return sum(self._tokens().values())

    @property
    def used_up(self) -> bool:
        return self.tokens >= settings.DEEP_RESEARCH_WALLET_MAX_TOKENS

    async def on_usage(self, message_id: str, model: str, usage: Usage) -> None:
        self._usage[message_id] = usage
        self._sent = usage.input_tokens + usage.cache_read_tokens + usage.cache_creation_tokens
        await self._save()

    def exceeded(self) -> str | None:
        """The time limit only. The loop ends itself at the token limit, after it ran the
        tools of the answer that reached it: that answer is already paid for."""
        return "time_limit" if self._seconds_left() <= 0 else None

    def refusal(self) -> str | None:
        limit = settings.DEEP_RESEARCH_WALLET_MAX_TOKENS
        reserve = min(self._sent + settings.DEEP_RESEARCH_WALLET_MAX_OUTPUT_TOKENS, limit / 2)
        if self.run.tool_calls >= self.run.limit_tool_calls:
            return "tool_limit"
        if self._seconds_left() <= self._reserve_seconds():
            return "time_limit"
        if self.full or limit - self.tokens <= reserve:
            return states.WALLET_LIMIT
        return None
