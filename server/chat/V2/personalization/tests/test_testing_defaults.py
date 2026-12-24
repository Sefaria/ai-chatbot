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


def test_every_message_switch_works_on_a_lab_deployment(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("PERSONALIZATION_LAB_SEED", "true")
    assert runtime.update_every_message("new-user") is False
    store.set_testing("new-user", update_every_message=True)
    assert runtime.update_every_message("new-user") is True
