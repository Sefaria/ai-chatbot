"""Research in chat history, in deleting a conversation, and in the purge of old runs."""

from datetime import timedelta
from io import StringIO

import pytest
from asgiref.sync import sync_to_async
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from chat.models import ChatMessage, ChatSession
from chat.V2.services import save_user_message
from research.models import ResearchEvent, ResearchRun, ResearchSource
from research.tests.helpers import OTHER_ID, STAFF_ID, token
from research.tests.worker_fixtures import READ, new_run, queued, reload, submit, worker

pytestmark = pytest.mark.django_db
S = ResearchRun.Status


@pytest.fixture(autouse=True)
def fast(research_on):
    research_on.DEEP_RESEARCH_POLL_SECONDS = 0.05
    research_on.DEEP_RESEARCH_MODEL = "claude-sonnet-4-6"
    return research_on


def researched(**fields) -> ResearchRun:
    run = queued(**fields)
    worker().run_once()
    return reload(run)


def ordinary(session_id: str, message_id: str) -> None:
    session, _ = ChatSession.objects.get_or_create(
        session_id=session_id, defaults={"user_id": f"user-{STAFF_ID}"}
    )
    actor = type("A", (), {"to_db_fields": lambda self: {"user_id": f"user-{STAFF_ID}"}})()
    save_user_message(session, actor, message_id, f"turn_{message_id}", "What is Shabbat?")


def history(session_id: str) -> list[dict]:
    query = {"userId": token(), "sessionId": session_id}
    return APIClient().get("/api/history", query).json()["messages"]


def conversations() -> dict[str, dict]:
    response = APIClient().get("/api/history/conversations", {"userId": token()})
    return {c["sessionId"]: c for c in response.json()["conversations"]}


def detail(session_id: str) -> dict:
    url = f"/api/history/conversations/{session_id}"
    return APIClient().get(url, {"userId": token()}).json()


def delete(session_id: str, user=STAFF_ID):
    url = f"/api/history/conversations/{session_id}"
    return APIClient().delete(url, {"userId": token(user)}, format="json")


def status_of(run, user=STAFF_ID):
    url = f"/api/v2/research/runs/{run.pk}"
    return APIClient().post(url, {"userId": token(user)}, format="json")


def run_ids(messages):
    return [(m["role"], m.get("researchRunId")) for m in messages]


# --- History ---


def test_the_question_and_the_report_name_their_run():
    run = researched()
    ordinary(run.session_id, "msg_plain")

    expected = [("user", str(run.id)), ("assistant", str(run.id)), ("user", None)]
    assert run_ids(history(run.session_id)) == expected
    assert run_ids(detail(run.session_id)["messages"]) == expected
    assert "researchRunId" not in history(run.session_id)[2]


def test_the_word_of_a_failure_names_its_run_too():
    run = queued()
    worker(research=[]).run_once()

    assert reload(run).status == S.FAILED
    assert run_ids(history(run.session_id)) == [("user", str(run.id)), ("assistant", str(run.id))]


def test_a_running_research_is_named_on_its_question():
    run = new_run(S.RUNNING)

    assert run_ids(history(run.session_id)) == [("user", str(run.id))]
    assert conversations()[run.session_id]["researchStatus"] == "running"


def test_list_rows_say_where_the_latest_research_stands():
    run = researched()
    later = new_run(S.PLAN_READY, session_id="sess_two_runs", message_id="msg_later")
    ResearchRun.objects.filter(pk=run.pk).update(
        session_id=later.session_id, created_at=timezone.now() - timedelta(hours=1)
    )
    ordinary("sess_plain", "msg_plain")

    rows = conversations()

    assert rows[later.session_id]["researchStatus"] == "plan_ready"
    assert "researchStatus" not in rows["sess_plain"]
    assert detail(later.session_id)["conversation"]["researchStatus"] == "plan_ready"
    url = f"/api/history/conversations/{later.session_id}"
    renamed = APIClient().patch(url, {"userId": token(), "title": "Shema"}, format="json")
    assert renamed.json()["conversation"]["researchStatus"] == "plan_ready"


def test_with_the_flag_off_history_is_as_it_was(fast):
    run = researched()
    fast.DEEP_RESEARCH_MODE = "off"

    assert all("researchRunId" not in m for m in history(run.session_id))
    assert "researchStatus" not in conversations()[run.session_id]


# --- Deleting a conversation ---


def assert_nothing_left(run):
    run = reload(run)
    assert (run.question, run.clarification, run.answer, run.title) == ("", "", "", "")
    assert (run.plan, run.notes, run.report, run.report_message_id) == ([], [], None, "")
    assert not ResearchEvent.objects.filter(run=run).exists()
    assert not ResearchSource.objects.filter(run=run).exists()
    assert status_of(run).status_code == 404


def test_deleting_a_conversation_deletes_its_research(fast):
    run = researched(clarification="Later codes?", answer="No", title="Evening Shema")
    assert ResearchSource.objects.filter(run=run).exists()
    fast.DEEP_RESEARCH_MODE = "off"  # what was kept while it was on is deleted all the same

    assert delete(run.session_id).status_code == 200

    fast.DEEP_RESEARCH_MODE = "staff"
    assert_nothing_left(run)
    assert reload(run).status == S.DONE


def test_deleting_does_not_give_the_run_or_its_cost_back():
    run = researched()
    cost = run.cost_usd

    delete(run.session_id)

    assert cost > 0 and reload(run).cost_usd == cost
    response = (
        APIClient().post("/api/v2/research/capability", {"userId": token()}, format="json").json()
    )
    assert response["runs_left"] == 2


def test_someone_else_cannot_delete_a_research():
    run = researched()

    assert delete(run.session_id, OTHER_ID).status_code == 404
    assert reload(run).report


def test_deleting_a_conversation_stops_its_run():
    run = queued()

    async def delete_now():
        await sync_to_async(delete)(run.session_id)

    w = worker(research=[READ, {"call": delete_now}, {"sleep": 5}, submit()])
    w.run_once()

    assert reload(run).status == S.CANCELLED
    assert_nothing_left(run)
    assert ChatMessage.objects.filter(session_id=run.session_id).count() == 1  # the question
    assert len(w.loop.replies) == 1  # nothing ran after the delete


# --- Purging old runs ---


def test_purge_deletes_old_runs_and_keeps_the_report_message(fast):
    fast.RESEARCH_RETENTION_DAYS = 90
    old = researched()
    recent = researched()
    ResearchRun.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=91))
    ResearchRun.objects.filter(pk=recent.pk).update(created_at=timezone.now() - timedelta(days=89))
    out = StringIO()

    call_command("purge_research", stdout=out)

    assert list(ResearchRun.objects.values_list("id", flat=True)) == [recent.pk]
    assert not ResearchEvent.objects.filter(run_id=old.pk).exists()
    assert not ResearchSource.objects.filter(run_id=old.pk).exists()
    assert ChatMessage.objects.get(message_id=old.report_message_id).content
    assert run_ids(history(old.session_id)) == [("user", None), ("assistant", None)]
    assert "1" in out.getvalue()
