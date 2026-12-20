"""Deleting a Sefaria account deletes that user's personalization data. Made-up text only."""

import logging
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from chat.models import (
    ChatMessage,
    ChatSession,
    LabJobLock,
    LabQuota,
    PersonalizationSettings,
    ProfileSection,
    ProfileWriterRun,
)
from chat.tests.test_streaming_integration import create_test_token
from chat.V2.personalization import profile_store as store
from chat.V2.personalization import quota
from chat.V2.personalization.settings_api import ACCOUNT_DELETE_AUDIENCE
from chat.V2.personalization.tracing import user_hash

pytestmark = pytest.mark.django_db

URL = "/api/v2/personalization/delete"
SECRET = "test-secret-for-account-delete"
USER_A = "a" * 64
USER_B = "b" * 64


@pytest.fixture(autouse=True)
def secret(settings, monkeypatch):
    settings.CHATBOT_USER_TOKEN_SECRET = SECRET
    # The production switch and the lab path are both off: deletion does not depend on the gate.
    settings.PERSONALIZATION_ENABLED = False
    settings.PERSONALIZATION_OVERRIDE_ENABLED = False


@pytest.fixture
def client():
    return APIClient()


def delete_token(user=USER_A, **payload):
    return create_test_token(
        user, SECRET, payload_override={"aud": ACCOUNT_DELETE_AUDIENCE, **payload}
    )


def seed(user, *, chats=True):
    now = timezone.now()
    store.set_instructions(user, "Answer briefly.")
    ProfileSection.objects.create(
        user_id=user, kind="core", key="role", heading="Role", body="Teacher", last_supported_at=now
    )
    ProfileWriterRun.objects.create(
        user_id=user, trigger="nightly", started_at=now, status="applied", profile_after="Teacher"
    )
    LabQuota.objects.create(scope="job", key=user, window_start=now, count=3)
    LabQuota.objects.create(scope="edit", key=user, window_start=now, count=1)
    LabJobLock.objects.create(user_id=user, running=True, started_at=now)
    if chats:
        ChatSession.objects.create(session_id=f"s-{user[:4]}", user_id=user)
        ChatMessage.objects.create(
            message_id=f"m-{user[:4]}",
            session_id=f"s-{user[:4]}",
            user_id=user,
            role=ChatMessage.Role.ASSISTANT,
            content="An answer",
            personalization={"notice": True},
        )


def personal_rows(user):
    return {
        "sections": ProfileSection.objects.filter(user_id=user).count(),
        "runs": ProfileWriterRun.objects.filter(user_id=user).count(),
        "quotas": LabQuota.objects.filter(key=user).count(),
        "locks": LabJobLock.objects.filter(user_id=user).count(),
        "notices": ChatMessage.objects.filter(user_id=user, personalization__isnull=False).count(),
    }


def test_deletes_only_that_users_rows_and_keeps_chats(client):
    seed(USER_A)
    seed(USER_B)
    now = timezone.now()
    LabQuota.objects.create(scope="job", key=quota.ALL_KEY, window_start=now, count=7)

    r = client.post(URL, {"userId": delete_token(USER_A)}, format="json")

    assert r.status_code == 200
    assert r.json() == {"deleted": True}
    assert r["Cache-Control"] == "no-store, private"
    assert personal_rows(USER_A) == dict.fromkeys(personal_rows(USER_A), 0)
    assert personal_rows(USER_B) == {
        "sections": 1,
        "runs": 1,
        "quotas": 2,
        "locks": 1,
        "notices": 1,
    }
    assert LabQuota.objects.filter(key=quota.ALL_KEY).get().count == 7
    # Chats are kept (an open question, not this change's scope).
    assert ChatMessage.objects.filter(user_id=USER_A).count() == 1
    assert ChatSession.objects.filter(user_id=USER_A).count() == 1
    assert store.get_settings(USER_B).instructions_text == "Answer briefly."


def test_a_user_with_chats_keeps_an_empty_row_with_everything_off(client):
    seed(USER_A)
    before = store.get_settings(USER_A).profile_revision

    client.post(URL, {"userId": delete_token(USER_A)}, format="json")

    row = store.get_settings(USER_A)
    assert row.instructions_text == ""
    assert row.instructions_updated_at is None
    assert not row.instructions_enabled and not row.profile_enabled
    assert row.profile_revision == before + 1
    # The nightly update no longer picks this user from their chats.
    assert USER_A not in store.users_to_screen()


def test_a_user_without_chats_keeps_the_empty_row_too(client):
    """A chat sent later with a token issued before the deletion must not start a new Profile."""
    seed(USER_A, chats=False)

    client.post(URL, {"userId": delete_token(USER_A)}, format="json")
    ChatMessage.objects.create(
        message_id="late",
        session_id="s-late",
        user_id=USER_A,
        role=ChatMessage.Role.USER,
        content="A question",
    )

    row = store.get_settings(USER_A)
    assert row.instructions_text == "" and not row.profile_enabled
    assert USER_A not in store.users_to_screen()


@pytest.mark.parametrize("chats", [True, False])
def test_a_job_that_read_the_profile_before_the_delete_cannot_write_it_back(client, chats):
    seed(USER_A, chats=chats)
    base = store.get_settings(USER_A).profile_revision

    client.post(URL, {"userId": delete_token(USER_A)}, format="json")

    section = store.SectionData(
        key="role",
        kind="core",
        heading="Role",
        body="Teacher",
        origin="inferred",
        last_supported_at=timezone.now(),
        position=0,
    )
    assert not store.replace_sections(
        USER_A, base, [section], updated_by="la", processed_through=None, set_notice=False
    )
    assert ProfileSection.objects.filter(user_id=USER_A).count() == 0


def test_idempotent(client):
    seed(USER_A)
    first = client.post(URL, {"userId": delete_token(USER_A)}, format="json")
    second = client.post(URL, {"userId": delete_token(USER_A)}, format="json")

    assert first.status_code == second.status_code == 200
    assert personal_rows(USER_A) == dict.fromkeys(personal_rows(USER_A), 0)
    assert PersonalizationSettings.objects.filter(user_id=USER_A).count() == 1


def test_also_clears_rows_under_the_raw_sefaria_id(client):
    seed(USER_A)
    seed("12345", chats=False)

    r = client.post(URL, {"userId": delete_token(USER_A, user_id=12345)}, format="json")

    assert r.status_code == 200
    for user in (USER_A, "12345"):
        assert personal_rows(user) == dict.fromkeys(personal_rows(user), 0)
    # The raw id gets no settings row of its own unless it has chats.
    assert not PersonalizationSettings.objects.filter(user_id="12345").exists()
    assert PersonalizationSettings.objects.filter(user_id=USER_A).exists()


def test_a_chat_token_still_works_on_the_chat_endpoints(client, settings, monkeypatch):
    settings.PERSONALIZATION_OVERRIDE_ENABLED = True
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("PERSONALIZATION_OVERRIDE_ALLOW_ALL", "true")
    r = client.get("/api/history/conversations", {"userId": create_test_token(USER_A, SECRET)})
    assert r.status_code == 200
    r = client.post(
        "/api/v2/personalization/settings",
        {"userId": create_test_token(USER_A, SECRET), "action": "get"},
        format="json",
    )
    assert r.status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"userId": ""},
        {"userId": 5},
        {"anonId": "anon-123"},
    ],
)
def test_refuses_a_missing_token(client, body):
    seed(USER_A)
    r = client.post(URL, body, format="json")
    assert r.status_code == 400
    assert personal_rows(USER_A)["sections"] == 1


def test_refuses_a_chat_token_without_the_delete_audience(client):
    seed(USER_A)
    r = client.post(URL, {"userId": create_test_token(USER_A, SECRET)}, format="json")
    assert r.status_code == 401
    assert personal_rows(USER_A)["sections"] == 1


@pytest.mark.parametrize(
    "token",
    [
        lambda: create_test_token(
            USER_A, "another-secret", payload_override={"aud": ACCOUNT_DELETE_AUDIENCE}
        ),
        lambda: delete_token(USER_A, aud="mcp"),
        lambda: create_test_token(
            USER_A,
            SECRET,
            expires_at=timezone.now() - timedelta(minutes=1),
            payload_override={"aud": ACCOUNT_DELETE_AUDIENCE},
        ),
        lambda: "not-a-token",
    ],
    ids=["wrong-secret", "wrong-audience", "expired", "garbage"],
)
def test_refuses_a_bad_token(client, token):
    seed(USER_A)
    r = client.post(URL, {"userId": token()}, format="json")
    assert r.status_code == 401
    assert personal_rows(USER_A)["sections"] == 1


def test_the_body_cannot_name_another_user(client):
    seed(USER_A)
    seed(USER_B)
    r = client.post(
        URL, {"userId": delete_token(USER_A), "user_id": USER_B, "id": USER_B}, format="json"
    )
    assert r.status_code == 200
    assert personal_rows(USER_B)["sections"] == 1


def test_a_delete_token_is_refused_by_the_chat_endpoints(client, settings):
    settings.PERSONALIZATION_OVERRIDE_ENABLED = True
    r = client.post(
        "/api/v2/personalization/settings",
        {"userId": delete_token(USER_A), "action": "get"},
        format="json",
    )
    assert r.status_code in (401, 404)
    r = client.get("/api/history/conversations", {"userId": delete_token(USER_A)})
    assert r.status_code == 403


def test_refuses_when_the_secret_is_unusable(client, settings):
    seed(USER_A)
    settings.CHATBOT_USER_TOKEN_SECRET = ""
    r = client.post(URL, {"userId": delete_token(USER_A)}, format="json")
    assert r.status_code == 503
    assert personal_rows(USER_A)["sections"] == 1


def test_one_audit_line_with_a_hash_and_counts_only(client, caplog):
    seed(USER_A)
    audit = logging.getLogger("chat.personalization.audit")
    audit.addHandler(caplog.handler)
    caplog.set_level(logging.INFO)
    try:
        token = delete_token(USER_A)
        client.post(URL, {"userId": token}, format="json")
    finally:
        audit.removeHandler(caplog.handler)

    lines = [r.getMessage() for r in caplog.records if r.name == "chat.personalization.audit"]
    assert lines == [
        f"personalization_audit action=account_delete user={user_hash(USER_A)} "
        "locks=1 notices=1 quotas=2 runs=1 sections=1"
    ]
    text = caplog.text
    assert USER_A not in text and token not in text and "Answer briefly." not in text


def test_store_refuses_the_shared_quota_keys():
    for key in (quota.ALL_KEY, quota.NIGHTLY_KEY, ""):
        with pytest.raises(ValueError):
            store.delete_user_data(key)
