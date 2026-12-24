"""The one server-side gate for personalization: who may use it, and where.

Two paths admit a signed-in user. The production switch, `PERSONALIZATION_ENABLED`, admits every
signed-in user in any environment, production included; turned off, it is the kill switch (the
settings endpoint is 404 and answers are unpersonalized). Without it, the lab path admits a user only
when `PERSONALIZATION_OVERRIDE_ENABLED` and `PERSONALIZATION_OVERRIDE_ALLOW_ALL` are set and
`ENVIRONMENT` names a non-production deployment. Anonymous and empty ids are refused on every path.

The lab-only controls (`lab_enabled()`: testing switches, Run Now, health) never follow the production
switch. They stay refused in production and beta, and when `ENVIRONMENT` is unset, whatever is set.
"""

from __future__ import annotations

import os

from django.conf import settings

# Values of the ENVIRONMENT variable on user-facing deployments: prod sets `prod` and beta sets
# `beta` (wiki runbooks/verify-first-party-user-agent-locally.md, from
# AppliedAI-Infrastructure#170). `production` is the spelling sefaria-eval uses.
PRODUCTION_ENVIRONMENTS = frozenset({"prod", "production", "beta"})

ANON_PREFIX = "anon:"


def _non_production_environment() -> bool:
    """True only when ENVIRONMENT names a deployment that is not production; unset is refused."""
    environment = (os.environ.get("ENVIRONMENT") or "").strip().lower()
    return bool(environment) and environment not in PRODUCTION_ENVIRONMENTS


def enabled_for(user_id: str) -> bool:
    """Whether personalization (settings, Profile, Instructions) is on for this user id."""
    if not user_id or user_id.startswith(ANON_PREFIX):
        return False
    if getattr(settings, "PERSONALIZATION_ENABLED", False) is True:
        return True
    if getattr(settings, "PERSONALIZATION_OVERRIDE_ENABLED", False) is not True:
        return False
    if not _non_production_environment():
        return False
    return os.environ.get("PERSONALIZATION_OVERRIDE_ALLOW_ALL") == "true"


def lab_enabled() -> bool:
    """Whether the lab-only controls (testing switches, run now, health) are available."""
    return os.environ.get("PERSONALIZATION_LAB_SEED") == "true" and _non_production_environment()


def nightly_enabled() -> bool:
    """Whether the nightly backstop runs. Off unless PERSONALIZATION_NIGHTLY_ENABLED is "true":
    Profiles update after every answer, so the nightly run is optional. Read at each run, so the
    switch takes effect on the next scheduled run without a deploy."""
    return os.environ.get("PERSONALIZATION_NIGHTLY_ENABLED", "").strip().lower() == "true"
