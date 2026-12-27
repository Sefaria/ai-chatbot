"""Model clients.

`AnthropicLLMClient` is the production path. `FakeLLMClient` is for tests.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

# USD per million input / output tokens; matched by model-id prefix (longest wins).
# Haiku 5.5: $0.10 in / $0.50 out up to 100K-token prompts (Anthropic pricing page, cached
# 2026-11-03; `main`'s model_pricing.json has no entry for it). Haiku 4.5: $1 / $5.
PRICES: dict[str, tuple[float, float]] = {
    "claude-haiku-4-5": (1.0, 5.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-4-6": (3.0, 15.0),
    "claude-sonnet-5-5": (2.0, 10.0),
}


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    prefixes = [p for p in PRICES if model.startswith(p)]
    if not prefixes:
        return 0.0
    price_in, price_out = PRICES[max(prefixes, key=len)]
    return (input_tokens * price_in + output_tokens * price_out) / 1_000_000


@dataclass
class LLMResult:
    text: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: int


class LLMClient(Protocol):
    def complete(
        self, *, system: str, user: str, model: str, max_tokens: int = 600, timeout: float = 20.0
    ) -> LLMResult: ...


class FakeLLMClient:
    """Test client: `responder(system, user) -> str`; tokens are len(text) // 4."""

    def __init__(self, responder: Callable[[str, str], str]):
        self.responder = responder
        self.calls: list[dict[str, str]] = []

    def complete(self, *, system, user, model, max_tokens=600, timeout=20.0):
        self.calls.append({"system": system, "user": user, "model": model, "timeout": timeout})
        text = self.responder(system, user)
        tokens_in = (len(system) + len(user)) // 4
        tokens_out = len(text) // 4
        return LLMResult(
            text, tokens_in, tokens_out, estimate_cost(model, tokens_in, tokens_out), 0
        )


class AnthropicLLMClient:
    """Production path: the Anthropic Messages API through the repo's tracked wrapper."""

    def __init__(self, client: Any = None, max_retries: int | None = None):
        self._client = client
        self._max_retries = max_retries  # None: the SDK default

    def with_max_retries(self, max_retries: int) -> AnthropicLLMClient:
        return AnthropicLLMClient(self._client, max_retries)

    def complete(self, *, system, user, model, max_tokens=600, timeout=20.0):
        from chat.V2.pricing import tracked_messages_create
        from chat.V2.utils import get_anthropic_client

        client = self._client or get_anthropic_client()
        if self._max_retries is not None:
            client = client.with_options(max_retries=self._max_retries)
        started = time.perf_counter()
        response = tracked_messages_create(
            client,
            model=model,
            max_tokens=max_tokens,
            temperature=0,
            timeout=timeout,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        text = "".join(b.text for b in response.content if getattr(b, "type", "") == "text")
        usage = response.usage
        tokens_in = (
            usage.input_tokens
            + (getattr(usage, "cache_creation_input_tokens", 0) or 0)
            + (getattr(usage, "cache_read_input_tokens", 0) or 0)
        )
        return LLMResult(
            text,
            tokens_in,
            usage.output_tokens,
            estimate_cost(model, tokens_in, usage.output_tokens),
            latency_ms,
        )


def is_transient(exc: BaseException) -> bool:
    """A model API error worth one more try: a timeout, a dropped connection, 429 or a 5xx.
    Anything else (a bad request, an auth error, our own budget running out) is not."""
    import anthropic

    if isinstance(exc, anthropic.APIConnectionError):  # includes APITimeoutError
        return True
    if isinstance(exc, anthropic.APIStatusError):
        return exc.status_code == 429 or exc.status_code >= 500
    return False


class BoundedLLMClient:
    """Wraps a model client with one shared deadline and a bounded retry of transient errors.

    Every call gets the time left of the budget as its timeout, and a call after the budget is
    spent fails at once with `TimeoutError`. A transient API error (`is_transient`) is retried at
    most `retries` times, with exponential backoff, while the budget still covers the wait. Wrap a
    client with its own retries off (`AnthropicLLMClient.with_max_retries(0)`), so they don't stack.
    """

    def __init__(
        self,
        llm: LLMClient,
        seconds: float,
        *,
        retries: int = 0,
        backoff: float = 1.0,
        sleep: Callable[[float], None] | None = None,
    ):
        self.llm, self.retries, self.backoff = llm, retries, backoff
        self._sleep = sleep or time.sleep
        self.end = time.monotonic() + seconds

    def complete(self, **kwargs):
        asked = kwargs.get("timeout")
        attempt = 0
        while True:
            left = self.end - time.monotonic()
            if left <= 0:
                raise TimeoutError("model call budget spent")
            kwargs["timeout"] = round(max(min(asked or left, left), 0.05), 2)
            try:
                return self.llm.complete(**kwargs)
            except Exception as exc:
                delay = self.backoff * 2**attempt
                if (
                    attempt >= self.retries
                    or not is_transient(exc)
                    or self.end - time.monotonic() <= delay
                ):
                    raise
                attempt += 1
                self._sleep(delay)


@dataclass
class Usage:
    """Tokens and cost summed over every model call of one run."""

    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    model: str = ""

    def add(self, result: LLMResult, model: str) -> None:
        self.input_tokens += result.input_tokens
        self.output_tokens += result.output_tokens
        self.cost_usd += result.cost_usd
        self.model = model


class MeteredLLMClient:
    """Adds every call's tokens and cost to `usage`, so a run's recorded cost covers all its calls
    (the never-store checks as well as the update)."""

    def __init__(self, llm: LLMClient, usage: Usage):
        self.llm, self.usage = llm, usage

    def complete(self, **kwargs):
        result = self.llm.complete(**kwargs)
        self.usage.add(result, kwargs.get("model", ""))
        return result
