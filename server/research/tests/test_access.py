import pytest

from chat.auth import Actor
from research.access import research_allowed

STAFF = Actor(user_id="hashed-a", sefaria_user_id="1001")
OTHER = Actor(user_id="hashed-b", sefaria_user_id="2002")
NO_SEFARIA_ID = Actor(user_id="1001")
ANONYMOUS = Actor(user_id="anon:abc", is_anonymous=True)


@pytest.mark.parametrize(
    "mode,actor,allowed",
    [
        ("off", STAFF, False),
        ("staff", STAFF, True),
        ("staff", OTHER, False),
        # Only the Sefaria id from the token counts, never the stored id.
        ("staff", NO_SEFARIA_ID, False),
        ("staff", ANONYMOUS, False),
        ("all", STAFF, True),
        ("all", OTHER, True),
        ("all", ANONYMOUS, False),
        ("everyone", STAFF, False),
    ],
)
def test_modes(settings, mode, actor, allowed):
    settings.DEEP_RESEARCH_MODE = mode
    settings.DEEP_RESEARCH_STAFF_USER_IDS = ["1001"]

    assert research_allowed(actor) is allowed


def test_empty_staff_list_means_nobody(settings):
    settings.DEEP_RESEARCH_MODE = "staff"
    settings.DEEP_RESEARCH_STAFF_USER_IDS = []

    assert research_allowed(STAFF) is False
