import copy
import dataclasses

import pytest


@pytest.fixture
def tune(settings):
    """Override personalization tunables for one test: `tune(job_per_hour=0)`. The override goes
    through the config's own validation; `_validate=False` allows a value outside the production
    range (a sub-second timeout, say). pytest-django restores the settings afterwards."""

    def apply(_validate=True, **overrides):
        if _validate:
            cfg = dataclasses.replace(settings.PERSONALIZATION, **overrides)
        else:
            cfg = copy.copy(settings.PERSONALIZATION)
            for name, value in overrides.items():
                object.__setattr__(cfg, name, value)
        settings.PERSONALIZATION = cfg
        return cfg

    return apply
