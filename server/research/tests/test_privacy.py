"""Whose a message is, and what the research tables hold about a person."""

import hashlib

import pytest
from rest_framework.test import APIClient

from chat.models import ChatMessage, ChatSession
from chat.tests.test_streaming_integration import create_test_token
from research.history import mark_messages
from research.models import ResearchEvent, ResearchRun, ResearchSource, ResearchWorker
from research.tests.helpers import SECRET
from research.worker import Worker

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("research_on")]

# A token whose ids are numbers, as Sefaria's are (invented)
RAW_ID = "987654321"


def post(path, **body):
    user = create_test_token(RAW_ID, SECRET, payload_override={"user_id": int(RAW_ID)})
    return APIClient().post(f"/api/v2/research/{path}", {"userId": user, **body}, format="json")


def create(message_id):
    return post("runs", sessionId="s1", messageId=message_id, text="A question?")


@pytest.fixture(autouse=True)
def _staff(research_on):
    research_on.DEEP_RESEARCH_STAFF_USER_IDS = [RAW_ID]


def test_no_research_table_holds_the_raw_sefaria_id():
    assert create("m1").status_code == 201

    rows = [
        row
        for model in (ResearchRun, ResearchEvent, ResearchSource, ResearchWorker)
        for row in model.objects.values()
    ]
    assert rows and RAW_ID not in str(rows)
    assert ResearchRun.objects.get().user_id == hashlib.sha256(RAW_ID.encode()).hexdigest()


def test_a_taken_message_id_is_answered_like_a_new_one_and_touches_nothing():
    ChatSession.objects.create(session_id="theirs", user_id="someone-else")
    ChatMessage.objects.create(
        message_id="taken", session_id="theirs", user_id="someone-else", role="user", content="Hi"
    )
    theirs = ChatMessage.objects.values().get()

    response = create("taken")

    assert response.status_code == 201
    assert response.json()["messageId"] == "taken"
    run = ResearchRun.objects.get()
    assert run.question_message_id != "taken"
    mine = ChatMessage.objects.get(message_id=run.question_message_id)
    assert (mine.session_id, mine.content) == ("s1", "A question?")

    # The saved answer is tied to the person's own question, not to the other row
    Worker(loop=None)._save_message(run, None)
    assert ChatMessage.objects.values().get(message_id="taken") == theirs
    mine.refresh_from_db()
    assert mine.response_message.session_id == "s1"
    marked = mark_messages([{"messageId": mine.message_id}], "s1", [run.user_id])
    assert marked[0]["researchRunId"] == str(run.id)
    # Sending it again is the person's own duplicate
    ResearchRun.objects.update(status="done")
    assert create("taken").status_code == 409
