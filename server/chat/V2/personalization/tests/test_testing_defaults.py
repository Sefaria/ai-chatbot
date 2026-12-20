"""The lab testing switches are off for a user with no saved choice; a saved choice wins. Made-up text only."""

import pytest

from chat.V2.personalization import profile_store as store
from chat.V2.personalization import runtime

pytestmark = pytest.mark.django_db


def test_new_user_without_a_row_gets_both_switches_off():
    s = store.get_settings("new-user")
    assert s.show_plain_response is False
    assert s.update_every_message is False


def test_saved_choice_of_on_is_kept():
    store.set_testing("u1", update_every_message=True, show_plain_response=True)
    s = store.get_settings("u1")
    assert s.show_plain_response is True
    assert s.update_every_message is True


def test_row_created_by_saving_instructions_gets_both_switches_off():
    store.set_instructions("u1", "be brief")
    s = store.get_settings("u1")
    assert s.show_plain_response is False
    assert s.update_every_message is False


@pytest.mark.parametrize("live", [False, True])
def test_every_message_switch_works_whatever_the_live_triggers(monkeypatch, settings, live):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("PERSONALIZATION_LAB_SEED", "true")
    settings.PERSONALIZATION_LIVE_TRIGGERS = live
    assert runtime.update_every_message("new-user") is False
    store.set_testing("new-user", update_every_message=True)
    assert runtime.update_every_message("new-user") is True


def test_live_triggers_default_to_off():
    from django.conf import settings as django_settings

    assert django_settings.PERSONALIZATION_LIVE_TRIGGERS is False
