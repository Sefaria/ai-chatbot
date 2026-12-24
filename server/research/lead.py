"""
The model that leads a research run: the plan, the research and the report.

DEEP_RESEARCH_MODEL_CHOICES lists what a person may choose from: Opus, the default, and Sonnet.
Empty means no choice, and every run uses DEEP_RESEARCH_MODEL. A run takes the person's choice when it is
created, for its plan, and again when it is started: the person chooses on the plan. An Opus the
API refuses gives way to Sonnet, once, and the run says so.
"""

import logging

from django.conf import settings

from chat.V2.pricing import compute_cost
from chatbot_server.model_defaults import RESEARCH_FALLBACK_MODEL as FALLBACK_MODEL
from chatbot_server.model_defaults import RESEARCH_MODEL as OPUS_MODEL

from .loop.base import ModelLoop, Usage
from .models import ResearchPreference

logger = logging.getLogger("chat.research")

# What the API answers to a model this organization may not use (data retention: a 400)
_REFUSALS = (400, 403, 404)


def problem() -> str:
    """Why these settings cannot be run with, or ""."""
    choices = settings.DEEP_RESEARCH_MODEL_CHOICES
    if choices and settings.DEEP_RESEARCH_MODEL not in choices:
        return "DEEP_RESEARCH_MODEL must be one of DEEP_RESEARCH_MODEL_CHOICES"
    for model in {settings.DEEP_RESEARCH_MODEL, FALLBACK_MODEL, *choices}:
        if compute_cost(model, 0, 0) is None:  # it would cost nothing against the limits
            return f"{model} has no price in model_pricing.json"
    return ""


def other(model: str) -> str:
    """What takes over from a model that refuses."""
    return FALLBACK_MODEL if "opus" in model else OPUS_MODEL


def preference(owner_ids: list[str]) -> str:
    rows = ResearchPreference.objects.filter(user_id__in=owner_ids).exclude(model="")
    chosen = rows.order_by("-updated_at").values_list("model", flat=True).first()
    in_list = chosen in settings.DEEP_RESEARCH_MODEL_CHOICES
    return chosen if in_list else settings.DEEP_RESEARCH_MODEL


def save_preference(user_id: str, model: str) -> None:
    ResearchPreference.objects.update_or_create(user_id=user_id, defaults={"model": model})


def at_start(run, owner_ids: list[str]) -> dict:
    """The run's model fields as the person's choice stands now that they start it.

    After a fallback while planning, the refused model is not taken up again.
    """
    if not settings.DEEP_RESEARCH_MODEL_CHOICES:
        return {}
    chosen = preference(owner_ids)
    if chosen in (run.model, run.model_fallback_from):
        return {}
    return {"model": chosen, "model_fallback_from": ""}


def as_choice(owner_ids: list[str]) -> dict:
    """What the API tells of the choice: nothing when there is none."""
    if not settings.DEEP_RESEARCH_MODEL_CHOICES:
        return {}
    return {"models": settings.DEEP_RESEARCH_MODEL_CHOICES, "model": preference(owner_ids)}


def told(run) -> dict:
    """A run's model, for its answer and its report's stats."""
    if not (settings.DEEP_RESEARCH_MODEL_CHOICES or run.model_fallback_from):
        return {}
    return {
        "model": run.model or settings.DEEP_RESEARCH_MODEL,
        "modelFallbackFrom": run.model_fallback_from or None,
    }


class FallbackLoop:
    """A loop that gives way to `second`, once: when the model refuses the task, and, with
    `on_status`, when the API refuses the model's first call."""

    def __init__(self, first: ModelLoop, second: ModelLoop, on_fallback, on_status: bool = True):
        self.first, self.second, self.on_fallback = first, second, on_fallback
        self.on_status = on_status

    @property
    def model(self) -> str:
        return self.first.model

    async def run(self, system, prompt, tools, limits, should_stop, on_usage, resume=None):
        answered = False

        async def usage(message_id: str, model: str, used: Usage) -> None:
            nonlocal answered
            answered = answered or used != Usage()
            await on_usage(message_id, model, used)

        rest = (tools, limits, should_stop, usage, resume)
        result = await self.first.run(system, prompt, *rest)
        status = getattr(result, "api_status", None)
        if result.ended == "refused" and resume and resume.again and not should_stop():
            # A new task, never the refused conversation again
            if not (prompt := await resume.again()):
                return result
        # A status after the model has worked is something else: that work is kept.
        elif self.on_status and not answered and status in _REFUSALS:
            logger.warning("research model refused status=%s, falling back", status)
        else:
            return result
        await self.on_fallback(result.cost_usd)  # what the first loop says it cost
        return await self.second.run(system, prompt, *rest)
