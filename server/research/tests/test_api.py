"""The /api/v2/research endpoints: who gets in, ownership, limits, bodies and moves."""

import threading
from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.utils import timezone
from rest_framework.test import APIClient

from chat.models import ChatMessage, ChatSession
from research.models import ResearchEvent, ResearchRun, ResearchWorker
from research.tests.helpers import OTHER_ID, STAFF_ID, make_run, token

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("research_on")]

BASE = "/api/v2/research"
ANON_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
UNKNOWN_RUN = "00000000-0000-4000-8000-000000000000"


def post(path, user=STAFF_ID, **body):
    if user:
        body = {"userId": token(user), **body}
    return APIClient().post(f"{BASE}/{path}", data=body, format="json")


def create(user=STAFF_ID, **body):
    values = {
        "sessionId": "sess_a",
        "messageId": "msg_a",
        "text": "How do the sources describe the evening Shema?",
        "locale": "en",
        **body,
    }
    return post("runs", user, **values)


def run_paths(run_id):
    """Every endpoint that names a run, with a valid body for it."""
    return [
        (f"runs/{run_id}", {}),
        (f"runs/{run_id}/answer", {"skip": True}),
        (f"runs/{run_id}/start", {}),
        (f"runs/{run_id}/stop", {}),
    ]


ALL_PATHS = [
    ("capability", {}),
    ("runs", {"sessionId": "s", "messageId": "m", "text": "q"}),
    ("active", {"sessionId": "s"}),
    ("preferences", {"sources": ["semantic"]}),
    *run_paths(UNKNOWN_RUN),
]


ALL_SOURCES = {"pageindex": True, "semantic": True, "topics": True, "dictionaries": True}


def assert_error(response, status, code):
    assert (response.status_code, response.json()["error"]) == (status, code)


# Who gets in


@pytest.mark.parametrize("path,body", ALL_PATHS)
def test_off_is_404_even_for_staff(research_on, path, body):
    research_on.DEEP_RESEARCH_MODE = "off"

    assert_error(post(path, **body), 404, "research_unavailable")
    assert_error(post(path, user=None), 404, "research_unavailable")


@pytest.mark.parametrize("path,body", ALL_PATHS)
def test_staff_mode_hides_it_from_everyone_else(path, body):
    response = post(path, user=OTHER_ID, context={"isStaff": True}, isStaff=True, **body)

    assert_error(response, 404, "research_unavailable")


@pytest.mark.parametrize("path,body", ALL_PATHS)
def test_logged_out_visitors_get_404(research_on, monkeypatch, path, body):
    research_on.DEEP_RESEARCH_MODE = "all"
    monkeypatch.setenv("CHATBOT_ALLOWED_SEFARIA_HOSTS", "www.sefaria.org")

    response = APIClient(HTTP_ORIGIN="https://www.sefaria.org").post(
        f"{BASE}/{path}", data={"anonId": ANON_ID, **body}, format="json"
    )

    assert_error(response, 404, "research_unavailable")


@pytest.mark.parametrize("path,body", ALL_PATHS)
def test_expired_token(path, body):
    expired = token(expires_at=timezone.now() - timedelta(minutes=1))

    response = post(path, user=None, userId=expired, **body)

    assert_error(response, 401, "userId_expired")


def test_all_mode_lets_any_signed_in_user_in(research_on):
    research_on.DEEP_RESEARCH_MODE = "all"

    assert post("capability", user=OTHER_ID).status_code == 200


def test_get_is_not_allowed():
    assert APIClient().get(f"{BASE}/capability").status_code == 405


# Ownership


@pytest.mark.parametrize("path,body", run_paths("RUN"))
def test_another_users_run_is_not_found(research_on, path, body):
    research_on.DEEP_RESEARCH_MODE = "all"
    run = make_run(status="plan_ready")

    response = post(path.replace("RUN", str(run.id)), user=OTHER_ID, **body)

    assert_error(response, 404, "not_found")
    run.refresh_from_db()
    assert run.status == "plan_ready"


@pytest.mark.parametrize("run_id", [UNKNOWN_RUN, "not-a-uuid"])
def test_unknown_run_is_not_found(run_id):
    for path, body in run_paths(run_id):
        assert_error(post(path, **body), 404, "not_found")


def test_another_users_session_is_not_found():
    ChatSession.objects.create(session_id="sess_a", user_id="someone-else")

    assert_error(create(), 404, "not_found")
    assert_error(post("active", sessionId="sess_a"), 404, "not_found")
    assert not ChatMessage.objects.exists()
    assert not ResearchRun.objects.exists()
    assert ChatSession.objects.get().user_id == "someone-else"


# Capability


def test_capability():
    assert post("capability").json() == {
        "enabled": True,
        "available": False,
        "runs_left": 3,
        "runs_total": 3,
        "minutes": [3, 8],
        "sources": ALL_SOURCES,
    }

    ResearchWorker.objects.create(worker_id="w", seen_at=timezone.now())
    assert post("capability").json()["available"] is True

    ResearchWorker.objects.update(seen_at=timezone.now() - timedelta(seconds=61))
    assert post("capability").json()["available"] is False


# Creating


def test_create_saves_the_question_as_a_user_message(monkeypatch):
    monkeypatch.setenv("CHATBOT_ALLOWED_SEFARIA_HOSTS", "www.sefaria.org.il")
    response = APIClient(HTTP_ORIGIN="https://www.sefaria.org.il").post(
        f"{BASE}/runs",
        data={
            "userId": token(),
            "sessionId": "sess_a",
            "messageId": "msg_a",
            "text": "מה אומרים המקורות על קריאת שמע של ערבית?",
            "locale": "he",
        },
        format="json",
    )

    assert response.status_code == 201
    run = ResearchRun.objects.get()
    assert response.json()["id"] == str(run.id)
    assert response.json()["status"] == "planning"
    assert response.json()["runsLeft"] == 2
    message = ChatMessage.objects.get()
    assert (message.message_id, message.role, message.content) == ("msg_a", "user", run.question)
    assert message.user_id == run.user_id == f"user-{STAFF_ID}"
    assert ChatSession.objects.get().message_count == 1
    assert (run.language, run.locale) == ("he", "he")
    assert run.sefaria_base_url == "https://www.sefaria.org.il"
    assert (run.limit_seconds, run.limit_tool_calls, run.limit_cost_usd) == (480, 40, Decimal("2"))


def test_one_unfinished_run_per_session():
    assert create().status_code == 201

    assert_error(create(messageId="msg_b"), 409, "wrong_state")
    assert ChatMessage.objects.count() == 1


def test_a_message_id_cannot_be_used_twice():
    assert create().status_code == 201
    ResearchRun.objects.update(status="done")

    assert_error(create(), 409, "wrong_state")


def test_one_research_with_a_full_report_to_a_session(research_on, monkeypatch):
    make_run(status="done", session_id="sess_a")
    ChatSession.objects.create(session_id="sess_a", user_id=f"user-{STAFF_ID}")
    checked = []
    monkeypatch.setattr("research.planner.guard", lambda text: checked.append(text) or 0)

    assert_error(create(), 409, "already_researched")

    # Refused before the guardrail is paid for, with nothing saved
    assert checked == []
    assert ResearchRun.objects.count() == 1 and ChatMessage.objects.count() == 0
    # Another conversation is free to
    assert create(sessionId="sess_b", messageId="msg_b").status_code == 201


def test_the_research_of_a_deleted_conversation_does_not_count(research_on):
    # As states.discard leaves it: emptied, its status and session kept
    make_run(status="done", session_id="sess_a", question="")
    ChatSession.objects.create(session_id="sess_a", user_id=f"user-{STAFF_ID}")

    assert create().status_code == 201


@pytest.mark.parametrize("status", ["failed", "expired", "cancelled", "partial", "stopped"])
def test_a_research_without_a_full_report_may_be_tried_again(research_on, status):
    make_run(status=status, session_id="sess_a", sources_read=1)
    ChatSession.objects.create(session_id="sess_a", user_id=f"user-{STAFF_ID}")

    assert create().status_code == 201


def test_daily_limit_saves_nothing():
    for _ in range(3):
        make_run(status="done")

    assert_error(create(), 429, "daily_limit")
    assert not ChatMessage.objects.exists()
    assert not ChatSession.objects.exists()


def test_runs_at_once(research_on):
    make_run(user=OTHER_ID, status="running")
    make_run(user=OTHER_ID, status="queued")

    assert_error(create(), 429, "busy")


def test_site_cost(research_on):
    research_on.DEEP_RESEARCH_SITE_COST_PER_DAY_USD = Decimal("3")
    make_run(user=OTHER_ID, status="done", cost_usd=Decimal("1.5"))

    assert_error(create(), 429, "busy")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("limit", ["per_user", "at_once"])
def test_two_requests_cannot_both_take_the_last_place(research_on, limit):
    if limit == "per_user":
        research_on.DEEP_RESEARCH_RUNS_PER_USER_PER_DAY = 1
        expected = "daily_limit"
    else:
        research_on.DEEP_RESEARCH_MAX_ACTIVE_RUNS = 1
        expected = "busy"
    barrier = threading.Barrier(2)
    responses = []

    def attempt(number):
        try:
            barrier.wait()
            responses.append(create(sessionId=f"sess_{number}", messageId=f"msg_{number}"))
        finally:
            connection.close()

    threads = [threading.Thread(target=attempt, args=(n,)) for n in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(r.status_code for r in responses) == [201, 429]
    assert [r.json()["error"] for r in responses if r.status_code == 429] == [expected]
    assert ResearchRun.objects.exclude(question="").count() == 1


# Bodies


@pytest.mark.parametrize(
    "path,body",
    [
        ("runs", {}),
        ("runs", {"sessionId": "s", "messageId": "m"}),
        ("runs", {"sessionId": "s", "messageId": "m", "text": "   "}),
        ("runs", {"sessionId": "s", "messageId": "m", "text": "x" * 4001}),
        ("runs", {"sessionId": "s" * 101, "messageId": "m", "text": "q"}),
        ("active", {}),
        ("runs/RUN", {"after": -1}),
        ("runs/RUN", {"after": "soon"}),
        ("runs/RUN/answer", {}),
        ("runs/RUN/answer", {"skip": False}),
        ("runs/RUN/answer", {"text": "yes", "skip": True}),
        ("runs/RUN/answer", {"text": "x" * 4001}),
        ("runs/RUN/start", {"plan": []}),
        ("runs/RUN/start", {"plan": "one line"}),
        ("runs/RUN/start", {"plan": ["a"] * 9}),
        ("runs/RUN/start", {"plan": ["a", " "]}),
        ("runs/RUN/start", {"plan": ["x" * 761]}),
    ],
)
def test_malformed_body(path, body):
    run = make_run(status="needs_answer" if path.endswith("answer") else "plan_ready")

    response = post(path.replace("RUN", str(run.id)), **body)

    assert_error(response, 400, "Invalid request")
    assert ResearchRun.objects.get().status == run.status


def test_body_that_is_not_json_or_not_an_object():
    for data in ("{", "[1]"):
        response = APIClient().post(f"{BASE}/runs", data=data, content_type="application/json")
        assert response.status_code == 400


def test_the_longest_accepted_bodies():
    assert create(text="x" * 4000).status_code == 201
    run = ResearchRun.objects.get()
    ResearchRun.objects.update(status="plan_ready")

    response = post(f"runs/{run.id}/start", plan=["x" * 200] * 5)

    assert response.json()["plan"] == ["x" * 200] * 5


# Moves


def test_answer():
    run = make_run(status="needs_answer", clarification="Which period?")

    response = post(f"runs/{run.id}/answer", text="The Mishnah")

    assert (response.status_code, response.json()["status"]) == (200, "planning")
    run.refresh_from_db()
    assert run.answer == "The Mishnah"


def test_skip_the_question():
    run = make_run(status="needs_answer", clarification="Which period?")

    assert post(f"runs/{run.id}/answer", skip=True).json()["status"] == "planning"


def test_start_keeps_the_plan_or_takes_the_edited_one():
    kept = make_run(status="plan_ready", plan=["a", "b"])
    edited = make_run(status="plan_ready", plan=["a", "b"])

    assert post(f"runs/{kept.id}/start").json()["plan"] == ["a", "b"]
    response = post(f"runs/{edited.id}/start", plan=["c"])
    assert (response.json()["status"], response.json()["plan"]) == ("queued", ["c"])


@pytest.mark.parametrize(
    "status,path",
    [
        ("planning", "answer"),
        ("plan_ready", "answer"),
        ("planning", "start"),
        ("queued", "start"),
        ("done", "start"),
        ("done", "stop"),
        ("expired", "stop"),
    ],
)
def test_wrong_state(status, path):
    run = make_run(status=status)
    body = {"skip": True} if path == "answer" else {}

    assert_error(post(f"runs/{run.id}/{path}", **body), 409, "wrong_state")


def test_wrong_state_is_reported_before_busy(research_on):
    research_on.DEEP_RESEARCH_MAX_ACTIVE_RUNS = 0
    run = make_run(status="done")

    assert_error(post(f"runs/{run.id}/start"), 409, "wrong_state")


@pytest.mark.parametrize("status,path", [("plan_ready", "start"), ("needs_answer", "answer")])
def test_making_a_run_active_again_respects_the_limits(research_on, status, path):
    research_on.DEEP_RESEARCH_MAX_ACTIVE_RUNS = 1
    make_run(user=OTHER_ID, status="running")
    run = make_run(status=status)
    body = {"skip": True} if path == "answer" else {"plan": ["c"]}

    assert_error(post(f"runs/{run.id}/{path}", **body), 429, "busy")
    run.refresh_from_db()
    assert (run.status, run.plan) == (status, [])


@pytest.mark.parametrize(
    "status,result",
    [("plan_ready", "cancelled"), ("queued", "cancelled"), ("running", "stopping")],
)
def test_stop(status, result):
    run = make_run(status=status)

    assert post(f"runs/{run.id}/stop").json()["status"] == result
    assert post(f"runs/{run.id}/stop").json()["status"] == result


def test_events_after_a_sequence_number():
    run = make_run(status="running")
    for seq in (1, 2, 3):
        ResearchEvent.objects.create(run=run, seq=seq, type="search", args={"query": str(seq)})

    assert [e["seq"] for e in post(f"runs/{run.id}").json()["events"]] == [1, 2, 3]
    assert post(f"runs/{run.id}", after=2).json()["events"] == [
        {"seq": 3, "type": "search", "args": {"query": "3"}}
    ]


def test_active():
    assert post("active", sessionId="sess_a").json() == {"run": None}
    created = create().json()

    assert post("active", sessionId="sess_a").json()["run"]["id"] == created["id"]

    ResearchRun.objects.update(status="done")
    assert post("active", sessionId="sess_a").json() == {"run": None}


def test_logs_hold_no_text(caplog):
    with caplog.at_level("DEBUG"):
        created = create(text="a very private question").json()
        post(f"runs/{created['id']}/stop")

    assert "private question" not in caplog.text


def test_the_minutes_shown_are_the_usual_ones_within_the_limit(settings):
    settings.DEEP_RESEARCH_MAX_SECONDS = 240
    settings.DEEP_RESEARCH_MAX_TOOL_CALLS = 60

    assert post("capability").json()["minutes"] == [3, 4]
    run = create().json()
    assert run["minutes"] == [3, 4]
    row = ResearchRun.objects.get(pk=run["id"])
    assert (row.limit_seconds, row.limit_tool_calls) == (240, 60)
