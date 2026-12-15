"""Product adapters. Each answers one question and returns the text plus latency.

LA and Claude take an injected transport so tests never touch the network; the default transports
are built lazily and are only used by a real run. Gemini and ChatGPT stay stubs until Yotam
approves keys and spend.
"""

import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

CLAUDE_BENCHMARK_MODEL = "claude-sonnet-5-5"


@dataclass(frozen=True)
class Answer:
    product: str
    question_id: str
    text: str
    latency_s: float
    cost_usd: float | None = None
    model: str | None = None


class Adapter(Protocol):
    product: str

    async def answer(self, question_id: str, question: str) -> Answer: ...


class LAAdapter:
    """Our endpoint. `send(session_id, text)` returns the dict that run_multiturn.send_turn returns."""

    product = "la"

    def __init__(self, send: Callable[[str, str], Awaitable[dict]], model: str | None = None):
        self._send = send
        self._model = model

    async def answer(self, question_id: str, question: str) -> Answer:
        result = await self._send(f"bench-{uuid.uuid4().hex[:12]}", question)
        return Answer(
            self.product,
            question_id,
            result["answer"],
            result["latency_s"],
            cost_usd=result.get("cost_usd"),
            model=self._model,
        )


class ClaudeAdapter:
    """Claude through the API with no Sefaria tools. `complete(model, question)` returns the answer text."""

    product = "claude"

    def __init__(
        self, complete: Callable[[str, str], Awaitable[str]], model: str = CLAUDE_BENCHMARK_MODEL
    ):
        self._complete = complete
        self._model = model

    async def answer(self, question_id: str, question: str) -> Answer:
        t0 = time.monotonic()
        text = await self._complete(self._model, question)
        return Answer(self.product, question_id, text, time.monotonic() - t0, model=self._model)


class _BlockedAdapter:
    product = ""

    async def answer(self, question_id: str, question: str) -> Answer:
        raise NotImplementedError(
            f"{self.product} adapter is a stub: keys and spend are not approved yet (Q2 A)"
        )


class GeminiAdapter(_BlockedAdapter):
    product = "gemini"


class ChatGPTAdapter(_BlockedAdapter):
    product = "chatgpt"
