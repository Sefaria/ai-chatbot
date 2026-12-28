"""
The model loop behind a small interface, so the worker does not depend on one provider.

A loop gives the model a system prompt, a task and some tools, runs until the model stops or
the caller says so, and reports the tokens of every message as it learns them.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True)
class ToolReply:
    text: str
    is_error: bool = False


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    schema: dict  # JSON Schema of the input
    run: Callable[[dict], Awaitable[ToolReply]]
    read_only: bool = False  # may run beside other such calls


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0


class Observer:
    """What a loop says of its messages, to whoever watches it (trace.py). This one ignores
    it all. `usage` is as the API names it; a later one adds to the earlier."""

    records = False  # whether it keeps what is said: the loop then asks for more of it

    def message_start(self, message_id: str, model: str, usage: dict) -> None: ...

    def block(self, message_id: str, kind: str, value) -> None:
        """One whole "text", "thinking" or "tool" ({id, name, input}) of a message."""

    def message_end(
        self,
        message_id: str,
        usage: dict | None = None,
        stop_reason: str | None = None,
        estimated: bool = False,
    ) -> None: ...

    def message_stop(self) -> None:
        """Nothing more will be said of the messages that have ended."""

    def compacted(self, details: dict, usage: "Usage") -> None: ...

    def refused(self, category: str) -> None: ...


@dataclass(frozen=True)
class Limits:
    max_turns: int
    max_cost_usd: Decimal
    effort: str = ""  # how much the model thinks; "" for DEEP_RESEARCH_EFFORT
    observer: Observer = field(default=Observer(), compare=False)


@dataclass
class LoopResult:
    text: str
    ended: str  # "end_turn", "stopped", "max_turns", "budget", "refused" or "error"
    usage: Usage = field(default_factory=Usage)
    cost_usd: float | None = None  # as the provider reports it, when it does


@dataclass(frozen=True)
class Resume:
    """What a loop asks its caller for, to carry a task on."""

    # The model ended its turn: what to tell it so that it goes on, or None to stop there.
    on_end: Callable[[], str | None] = lambda: None
    # The model refused: the task for a new start on another one (lead.FallbackLoop), or None
    # when there is nothing left to start for.
    again: Callable[[], Awaitable[str | None]] | None = None


ShouldStop = Callable[[], bool]
# (message id, model, usage). A message may be reported again as its usage grows.
OnUsage = Callable[[str, str, Usage], Awaitable[None]]


class ModelLoop(Protocol):
    async def run(
        self,
        system: str,
        prompt: str,
        tools: list[Tool],
        limits: Limits,
        should_stop: ShouldStop,
        on_usage: OnUsage,
        resume: Resume | None = None,
    ) -> LoopResult: ...


class Stopped(Exception):
    """should_stop() said so."""


async def unless_stopped(awaitable, should_stop: ShouldStop, interval: float = 0.1):
    """Await, asking should_stop() meanwhile; cancel and raise Stopped when it says so."""
    pending = asyncio.ensure_future(awaitable)
    try:
        while not pending.done():
            if should_stop():
                raise Stopped
            await asyncio.wait({pending}, timeout=interval)
        return pending.result()
    finally:
        if not pending.done():
            pending.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pending
