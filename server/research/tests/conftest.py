from decimal import Decimal

import pytest

from research.tests.helpers import SECRET, STAFF_ID


@pytest.fixture
def research_on(settings):
    """Staff mode with one staff member, and the default limits whatever the environment says."""
    settings.CHATBOT_USER_TOKEN_SECRET = SECRET
    settings.DEEP_RESEARCH_MODE = "staff"
    settings.DEEP_RESEARCH_STAFF_USER_IDS = [STAFF_ID]
    settings.DEEP_RESEARCH_MAX_SECONDS = 480
    settings.DEEP_RESEARCH_MIN_MINUTES = 3
    settings.DEEP_RESEARCH_MAX_TOOL_CALLS = 40
    settings.DEEP_RESEARCH_MAX_COST_USD = Decimal("2")
    settings.DEEP_RESEARCH_RUNS_PER_USER_PER_DAY = 3
    settings.DEEP_RESEARCH_SITE_COST_PER_DAY_USD = Decimal("50")
    settings.DEEP_RESEARCH_MAX_ACTIVE_RUNS = 2
    return settings
