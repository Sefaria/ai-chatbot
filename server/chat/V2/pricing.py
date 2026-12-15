"""
Pricing utility — token usage to USD conversion + per-turn cost accumulation.

Pricing data is loaded from model_pricing.json (auto-updated from LiteLLM via
GitHub Action) with the hand-kept rows of model_pricing_overrides.json merged on
top, so the weekly update never deletes a manual price. CostAccumulator collects auxiliary LLM costs during a turn via
a contextvars.ContextVar so services don't need to thread usage through returns.
"""

import contextvars
import json
import logging
import threading
from pathlib import Path

logger = logging.getLogger("chat.pricing")

_PRICING_PATH = Path(__file__).parent / "model_pricing.json"
_OVERRIDES_PATH = Path(__file__).parent / "model_pricing_overrides.json"


def _load_pricing(
    base_path: Path = _PRICING_PATH, overrides_path: Path = _OVERRIDES_PATH
) -> dict[str, dict[str, float]]:
    """Generated prices plus manual overrides (an override wins over a generated row)."""
    pricing = json.loads(base_path.read_text())
    if overrides_path.is_file():
        pricing.update(json.loads(overrides_path.read_text()))
    return pricing


_MODEL_PRICING: dict[str, dict[str, float]] = _load_pricing()


def compute_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_creation_tokens: int = 0,
    cache_read_tokens: int = 0,
) -> float | None:
    """Compute USD cost from token counts and model name.

    `input_tokens` is the non-cached input count (Anthropic reports cached
    tokens separately in `cache_creation_input_tokens` / `cache_read_input_tokens`).
    Cache token costs contribute 0 if the pricing entry lacks cache fields.

    Returns None if the model isn't in the pricing table.
    """
    pricing = _MODEL_PRICING.get(model)
    if pricing is None:
        return None
    return (
        (input_tokens * pricing["input_cost_per_token"])
        + (output_tokens * pricing["output_cost_per_token"])
        + (cache_creation_tokens * pricing.get("cache_creation_input_token_cost", 0))
        + (cache_read_tokens * pricing.get("cache_read_input_token_cost", 0))
    )


# --- Cost accumulator (per-turn context) ---

_cost_accumulator_var: contextvars.ContextVar["CostAccumulator | None"] = contextvars.ContextVar(
    "cost_accumulator", default=None
)


class CostAccumulator:
    """Collects LLM costs during a single turn. Mutable so changes are visible
    across asyncio.to_thread boundaries (ContextVar copies the reference).
    `add` is thread-safe: the appetizer thread and the agent thread both add."""

    def __init__(self) -> None:
        self._total: float = 0.0
        self._lock = threading.Lock()

    def add(
        self,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cache_creation_tokens: int = 0,
        cache_read_tokens: int = 0,
    ) -> None:
        cost = compute_cost(
            model,
            input_tokens,
            output_tokens,
            cache_creation_tokens,
            cache_read_tokens,
        )
        if cost is not None:
            with self._lock:
                self._total += cost
        elif (
            input_tokens > 0
            or output_tokens > 0
            or cache_creation_tokens > 0
            or cache_read_tokens > 0
        ):
            logger.warning(f"No pricing for model: {model}")

    def add_from_response(self, model: str, response) -> None:
        """Add cost from an Anthropic Messages API response.

        Pulls input/output and cache token counts from `response.usage`. Cache
        fields are Optional[int] in the SDK (None when the model doesn't use
        prompt caching), so we normalize to 0.
        """
        usage = response.usage
        self.add(
            model,
            usage.input_tokens,
            usage.output_tokens,
            cache_creation_tokens=getattr(usage, "cache_creation_input_tokens", None) or 0,
            cache_read_tokens=getattr(usage, "cache_read_input_tokens", None) or 0,
        )

    @property
    def total(self) -> float:
        return self._total


def init_cost_accumulator() -> CostAccumulator:
    """Create a fresh accumulator and store it in the current context.

    Pair with reset_cost_accumulator() in a try/finally to avoid leaking the
    reference across requests on reused worker threads.
    """
    acc = CostAccumulator()
    _cost_accumulator_var.set(acc)
    return acc


def bind_cost_accumulator(accumulator: CostAccumulator) -> None:
    """Bind an existing accumulator into the current context.

    For threads started without `contextvars.copy_context()` — the accumulator
    is captured by closure but the ContextVar itself isn't. Call this from
    the new thread so guardrail/router's `get_cost_accumulator()` resolves.
    """
    _cost_accumulator_var.set(accumulator)


def reset_cost_accumulator() -> None:
    """Clear the accumulator from the current context."""
    _cost_accumulator_var.set(None)


def get_cost_accumulator() -> CostAccumulator | None:
    """Retrieve the current turn's accumulator, or None if not initialized."""
    return _cost_accumulator_var.get()


_UNSUPPORTED_SAMPLING_KEYS = ("temperature", "top_p", "top_k")


def _normalize_messages_create_kwargs(kwargs: dict) -> dict:
    """Drop sampling kwargs the current Anthropic API no longer accepts.

    These were previously routed into `extra_body` as a passthrough for
    SDK versions that removed them as typed params on messages.create(),
    on the assumption the API would still accept them as raw fields. That
    assumption no longer holds -- the API now rejects them outright, in
    extra_body or not, with "<key>: Extra inputs are not permitted" (seen
    breaking the guardrail/summarization/appetizer/router calls in
    production). Until the API exposes a supported way to control
    sampling for the affected models, call sites that want deterministic
    output have no client-side lever here; just drop the keys instead of
    sending a request that will 400.
    """
    for key in _UNSUPPORTED_SAMPLING_KEYS:
        kwargs.pop(key, None)
    return kwargs


def tracked_messages_create(client, **kwargs):
    """Anthropic `messages.create` wrapper that records cost via the accumulator.

    Use in place of `client.messages.create(...)` for any auxiliary LLM call
    whose cost should roll up into the per-turn total. No-op (just forwards)
    when no accumulator is bound.
    """
    kwargs = _normalize_messages_create_kwargs(kwargs)
    response = client.messages.create(**kwargs)
    accumulator = get_cost_accumulator()
    if accumulator and (model := kwargs.get("model")):
        accumulator.add_from_response(model, response)
    return response
