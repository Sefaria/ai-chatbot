"""The production switch: what a signed-in user gets in production, and what stays lab-only there.

Made-up text and throwaway user ids only. Every production path runs with `ENVIRONMENT` set to a
production value, `PERSONALIZATION_ENABLED` on and the lab seed on, so the lab refusal is what is tested.
"""

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from chat.tests.test_streaming_integration import create_test_token
from chat.V2 import views
from chat.V2.personalization import gate, runtime
from chat.V2.personalization import profile_store as store
from chat.V2.personalization.profile_store import SectionData

from .test_triggers import (
    queued_calls,  # noqa: F401 (the "queued" fixture)
    send,
)

pytestmark = pytest.mark.django_db

URL = "/api/v2/personalization/settings"
SECRET = "test-secret-for-prod-switch"
USER = "prod-user-1"
PRODUCTION = ["prod", "production", "beta", ""]


@pytest.fixture(autouse=True)
def production(settings, monkeypatch):
    settings.PERSONALIZATION_ENABLED = True
    settings.PERSONALIZATION_OVERRIDE_ENABLED = False
    settings.CHATBOT_USER_TOKEN_SECRET = SECRET
    monkeypatch.setenv("PERSONALIZATION_LAB_SEED", "true")
    monkeypatch.setenv("PERSONALIZATION_OVERRIDE_ALLOW_ALL", "true")
    monkeypatch.setenv("ENVIRONMENT", "prod")


def call(action, **fields):
    body = {"userId": create_test_token(USER, SECRET), "action": action, **fields}
    return APIClient().post(URL, body, format="json")


def add_profile():
    store.replace_sections(
        USER,
        0,
        [
            SectionData(
                key="reply_language",
                kind="core",
                heading="Reply language",
                body="English.",
                origin="inferred",
                last_supported_at=timezone.now(),
                position=0,
            )
        ],
        updated_by="la",
        processed_through=None,
        set_notice=False,
    )


@pytest.mark.parametrize("environment", PRODUCTION)
def test_the_switch_admits_a_signed_in_user_and_the_lab_stays_refused(monkeypatch, environment):
    monkeypatch.setenv("ENVIRONMENT", environment)
    assert gate.enabled_for(USER) is True
    assert gate.lab_enabled() is False


@pytest.mark.parametrize("environment", PRODUCTION)
def test_lab_only_actions_are_404_in_production(monkeypatch, environment):
    monkeypatch.setenv("ENVIRONMENT", environment)
    for action, fields in (
        ("run_now", {"kind": "session"}),
        ("set_testing", {"updateEveryMessage": True}),
        ("health", {}),
    ):
        assert call(action, **fields).status_code == 404, action


def test_state_is_lab_free_in_production():
    add_profile()
    body = call("get").json()
    assert body["labEnabled"] is False
    assert "recentRuns" not in body
    assert "jobState" not in body
    assert "testing" not in body  # no switch values or diagnostics for a non-lab user


def test_the_profile_is_still_shown_in_production():
    add_profile()
    body = call("get").json()
    assert body["profile"]["text"] == "# Reply language\nEnglish."


def test_no_profile_used_line_is_requested():
    add_profile()
    store.set_instructions(USER, "Answer briefly.")
    context = runtime.context_for_request(USER, plain=False)
    assert context.profile_text and context.instructions_text
    assert not hasattr(context, "ask_profile_used")
    assert "personalization_profile_used" not in context.meta["prompt_versions"]


def test_profile_and_instructions_are_not_in_the_trace_metadata_in_production():
    add_profile()
    store.set_instructions(USER, "Answer briefly.")
    meta = runtime.context_for_request(USER, plain=False).meta
    assert meta["personalized"] is True
    assert "profile_injected" not in meta
    assert "instructions_injected" not in meta


def test_lab_compare_is_ignored_in_production(monkeypatch):
    context = {"labCompare": True, "personalizationMode": "off"}
    assert views._lab_compare_hidden(USER, context) is False
    # The same request is honoured on a lab deployment, so the check above can fail.
    monkeypatch.setenv("ENVIRONMENT", "dev")
    assert views._lab_compare_hidden(USER, context) is True


def test_update_every_message_switch_does_nothing_in_production():
    assert store.get_settings(USER).update_every_message is False  # off by default
    store.set_testing(USER, update_every_message=True)  # and a stored "on" is still ignored
    assert runtime.update_every_message(USER) is False


def test_a_reply_in_production_queues_nothing_on_the_default_switch(queued):
    send("sess-1", "m1")
    send("sess-1", "m2")
    assert queued == []


def test_a_reply_in_production_queues_nothing_when_the_switch_is_off(queued, settings):
    settings.PERSONALIZATION_ENABLED = False
    send("sess-1", "m1")
    assert queued == []


def test_the_kill_switch_is_404_and_unpersonalized(queued, settings):
    add_profile()
    store.set_instructions(USER, "Answer briefly.")
    settings.PERSONALIZATION_ENABLED = False
    assert call("get").status_code == 404
    assert runtime.context_for_request(USER, plain=False).profile_text is None
    assert runtime.context_for_request(USER, plain=False).instructions_text is None


@pytest.mark.parametrize("environment", ["prod", "beta", ""])
def test_every_message_switch_queues_every_reply_in_any_environment(
    queued, settings, monkeypatch, environment
):
    monkeypatch.setenv("ENVIRONMENT", environment)
    settings.PERSONALIZATION_EVERY_MESSAGE = True
    send("sess-1", "m1")
    send("sess-1", "m2")
    assert queued == [("user_123", "every_message")] * 2  # the user id send() uses


def test_every_message_switch_does_not_pass_a_closed_gate(queued, settings):
    settings.PERSONALIZATION_ENABLED = False
    settings.PERSONALIZATION_EVERY_MESSAGE = True
    send("sess-1", "m1")
    assert queued == []


def test_every_message_switch_does_not_pass_the_plain_arm(queued, settings):
    settings.PERSONALIZATION_EVERY_MESSAGE = True
    send("sess-1", "m1", context={"personalizationMode": "off"})
    assert queued == []


def test_the_trace_opt_in_records_the_injected_text_in_production(settings):
    settings.PERSONALIZATION_TRACE_INJECTED = True
    add_profile()
    store.set_instructions(USER, "Answer briefly.")
    meta = runtime.context_for_request(USER, plain=False).meta
    assert meta["instructions_injected"] == "Answer briefly."
    assert "English." in meta["profile_injected"]
