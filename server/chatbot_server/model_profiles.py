"""Model profiles: one place that names every model id, prompt slug and API quirk
for a given answer model.

Pure Python (no Django, no other imports) so prompt push scripts can import it.
ANSWER_MODEL_PROFILE (settings) picks the active profile; see docs/MODEL_UPGRADE.md
for how to add one. Env overrides (AGENT_MODEL, CORE_PROMPT_SLUG, ...) still win
over the profile, see resolve_settings().
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

DEFAULT_PROFILE = "sonnet-4-6"


@dataclass(frozen=True)
class ModelProfile:
    name: str
    # Answer model and its thinking / effort settings.
    agent_model: str
    thinking: str | None  # "disabled", "adaptive" or None (send nothing)
    effort: str | None  # "low".."max" or None (send nothing, model default)
    # Prompts: Braintrust slugs, and the repo files they are pushed from (fallback copy).
    core_prompt_slug: str
    response_format_prompt_slug: str
    core_prompt_file: str
    response_format_prompt_file: str
    # Small models and their output caps.
    appetizer_model: str
    appetizer_max_tokens: int
    router_model: str
    router_max_tokens: int
    rewriter_max_tokens: int
    guardrail_model: str
    guardrail_max_tokens: int
    summary_model: str
    summary_max_tokens: int


_MODEL_GENERATION = re.compile(r"^claude-(?:opus|sonnet|haiku)-(\d+)")


def is_5x_model(model_id: str | None) -> bool:
    """True for Claude 5.x ids. They return HTTP 400 for non-default temperature/top_p/top_k and
    for forced tool_choice any/tool; Sonnet 5.5 also rejects thinking type "disabled".

    The API differences follow the model id actually sent (env overrides included), never the profile.
    """
    match = _MODEL_GENERATION.match(model_id or "")
    return bool(match) and int(match.group(1)) >= 5


def sampling_kwargs(model_id: str | None, temperature: float) -> dict[str, Any]:
    """`temperature` for messages.create, or nothing on models that reject it."""
    return {} if is_5x_model(model_id) else {"temperature": temperature}


def supports_forced_tool_choice(model_id: str | None) -> bool:
    return not is_5x_model(model_id)


def tool_choice_kwargs(model_id: str | None, tool_name: str) -> dict[str, Any]:
    """Force `tool_name` where the model allows it, else let the model choose (auto)."""
    if supports_forced_tool_choice(model_id):
        return {"tool_choice": {"type": "tool", "name": tool_name}}
    return {"tool_choice": {"type": "auto"}}


def thinking_for_model(model_id: str | None, profile: ModelProfile) -> str | None:
    """Thinking type to send for `model_id`: adaptive on 5.x, else the profile's choice limited to disabled."""
    if is_5x_model(model_id):
        return "adaptive"
    return "disabled" if profile.thinking else None


def effort_for_model(model_id: str | None, profile: ModelProfile) -> str | None:
    """Effort to send for `model_id`: the profile's on 5.x models, nothing on older ones."""
    return profile.effort if is_5x_model(model_id) else None


_SONNET_4_6 = ModelProfile(
    name="sonnet-4-6",
    agent_model="claude-sonnet-4-6",
    thinking="disabled",
    effort=None,
    core_prompt_slug="core-8fbc",
    response_format_prompt_slug="response-format",
    core_prompt_file="prompts/prompt_text/core.md",
    response_format_prompt_file="prompts/prompt_text/response_format.md",
    appetizer_model="claude-sonnet-4-6",
    appetizer_max_tokens=300,
    router_model="claude-haiku-4-5-20251001",
    router_max_tokens=256,
    rewriter_max_tokens=512,
    guardrail_model="claude-haiku-4-5-20251001",
    guardrail_max_tokens=256,
    summary_model="claude-haiku-4-5-20251001",
    summary_max_tokens=500,
)

# Sonnet 5.5 / Haiku 5.5 return HTTP 400 for non-default temperature/top_p/top_k and for forced
# tool_choice any/tool; Sonnet 5.5 rejects thinking type "disabled"; small-call max_tokens >= 1000.
_SONNET_5_5 = ModelProfile(
    name="sonnet-5-5",
    agent_model="claude-sonnet-5-5",
    thinking="adaptive",
    effort="high",
    core_prompt_slug="core-sonnet55-sandbox",
    response_format_prompt_slug="response-format-sonnet55-sandbox",
    # Sonnet 5.5 prompts (v2.6): sent by hand to the sandbox slugs before the preview evals, and the profile
    # is flipped only if the rollout gate in docs/MODEL_UPGRADE.md passes; not in push-prompts.yml.
    core_prompt_file="prompts/prompt_text/core_sonnet55.md",
    response_format_prompt_file="prompts/prompt_text/response_format_sonnet55.md",
    appetizer_model="claude-haiku-5-5",
    appetizer_max_tokens=1000,
    router_model="claude-haiku-5-5",
    router_max_tokens=1000,
    rewriter_max_tokens=1000,
    guardrail_model="claude-haiku-5-5",
    guardrail_max_tokens=1000,
    summary_model="claude-haiku-5-5",
    summary_max_tokens=1000,
)

PROFILES: dict[str, ModelProfile] = {p.name: p for p in (_SONNET_4_6, _SONNET_5_5)}


def get_profile(name: str | None = None) -> ModelProfile:
    name = name or DEFAULT_PROFILE
    try:
        return PROFILES[name]
    except KeyError:
        raise ValueError(
            f"Unknown ANSWER_MODEL_PROFILE {name!r}; known profiles: {', '.join(sorted(PROFILES))}"
        ) from None


# setting name -> (env var, profile field). The env var, when set, wins over the profile.
_SETTING_SOURCES: dict[str, tuple[str, str]] = {
    "AGENT_MODEL": ("AGENT_MODEL", "agent_model"),
    "APPETIZER_MODEL": ("APPETIZER_MODEL", "appetizer_model"),
    "GUARDRAIL_MODEL": ("GUARDRAIL_MODEL", "guardrail_model"),
    "ROUTER_MODEL": ("ROUTER_MODEL", "router_model"),
    "SUMMARY_MODEL": ("SUMMARY_MODEL", "summary_model"),
    "CORE_PROMPT_SLUG": ("CORE_PROMPT_SLUG", "core_prompt_slug"),
    "RESPONSE_FORMAT_PROMPT_SLUG": ("RESPONSE_FORMAT_PROMPT_SLUG", "response_format_prompt_slug"),
}


def resolve_settings(profile_name: str | None, environ: Mapping[str, str]) -> dict[str, str]:
    """Model ids and prompt slugs for the profile, with env overrides applied."""
    profile = get_profile(profile_name)
    return {
        setting: environ.get(env_var) or getattr(profile, field)
        for setting, (env_var, field) in _SETTING_SOURCES.items()
    }
