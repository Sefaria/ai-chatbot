"""
The exact run object for every status.

fixtures/contract/<status>.json is what the widget is built against: change one only
together with the widget.
"""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import pytest
from rest_framework.test import APIClient

from research import states
from research.models import ResearchEvent, ResearchRelayTurn, ResearchRun
from research.tests.helpers import make_run, token

FIXTURES = Path(__file__).parent / "fixtures" / "contract"
NOW = datetime(2027, 1, 5, 12, 0, tzinfo=UTC)
RUN_ID = UUID("11111111-1111-4111-8111-111111111111")
TURN_ID = UUID("22222222-2222-4222-8222-222222222222")
STATUSES = ResearchRun.Status.values

PLAN = [
    "When the evening Shema may be said\n- The Mishnah in Berakhot\n- Who differs on the hour",
    "How the Talmud explains the time\n- The first sugya\n- Rashi and Tosafot",
    "Where the commentators disagree\n- The codes\n- Their commentaries",
]
EVENTS = [
    ("search", {"query": "evening Shema time"}),
    ("read", {"ref": "Mishnah Berakhot 1:1", "he": "משנה ברכות א׳:א׳", "category": "Mishnah"}),
    ("links", {"ref": "Mishnah Berakhot 1:1", "he": "משנה ברכות א׳:א׳"}),
    ("browse", {"title": "Berakhot", "he": "ברכות"}),
]
RULING_REF = "Mishnah Berakhot 1:1"
SOURCE = {
    "ref": RULING_REF,
    "he": "משנה ברכות א׳:א׳",
    "url": "https://www.sefaria.org/Mishnah_Berakhot.1.1",
    "version": "Torat Emet 357",
    "language": "he",
    "category": "Mishnah",
}


def report(partial_reason=None):
    return {
        "lang": "en",
        "title": "The time for the evening Shema",
        "short_answer": [
            {
                "kind": "claim",
                "text": "The Mishnah records more than one view of the latest time.",
                "refs": [RULING_REF],
            }
        ],
        "findings": [
            {
                "heading": "The Mishnah",
                "items": [
                    {
                        "kind": "quote",
                        "text": "מאימתי קורין את שמע בערבין",
                        "ref": RULING_REF,
                        "translation": "From when may one recite the Shema in the evening?",
                        "translated_by": "assistant",
                    },
                    {
                        "kind": "synthesis",
                        "text": "The discussion starts from when the time begins.",
                        "refs": [RULING_REF],
                    },
                ],
            }
        ],
        "disagreements": [
            {
                "topic": "The latest time",
                "positions": [
                    {
                        "holder": "Rabbi Eliezer",
                        "text": "Until the end of the first watch.",
                        "refs": [RULING_REF],
                    },
                    {"holder": "The Sages", "text": "Until midnight.", "refs": [RULING_REF]},
                ],
            }
        ],
        "not_found": ["A source on this question before the Mishnah."],
        "sources": [SOURCE],
        "partial": partial_reason is not None,
        "partial_reason": partial_reason,
        "stats": {"sources": 1, "minutes": 3},
    }


def ago(seconds):
    return NOW - timedelta(seconds=seconds)


PLANNED = {
    "plan": PLAN,
    "plan_report": "a comparison of views\nthe central passages",
    "title": "The time for the evening Shema",
}
STARTED = {**PLANNED, "started_at": ago(95), "sources_read": 1}
ENDED = {**STARTED, "finished_at": ago(5)}
# What a run in each status holds, and its events.
RUNS = {
    "planning": ({}, []),
    "needs_answer": ({"clarification": "Should I include later halakhic codes?"}, []),
    "plan_ready": (PLANNED, []),
    "queued": (PLANNED, []),
    "running": (STARTED, EVENTS),
    "stopping": ({**STARTED, "stop_requested": True, "stop_reason": "user"}, EVENTS),
    "done": (
        {**ENDED, "report": report(), "report_message_id": "msg_report"},
        [*EVENTS, ("check", {}), ("write", {})],
    ),
    "partial": (
        {
            **ENDED,
            "stop_reason": "time_limit",
            "report": report("limit"),
            "report_message_id": "msg_report",
        },
        [*EVENTS, ("check", {}), ("write", {})],
    ),
    "stopped": (
        {
            **ENDED,
            "stop_requested": True,
            "stop_reason": "user",
            "report": report("stopped"),
            "report_message_id": "msg_report",
        },
        EVENTS,
    ),
    "failed": (
        {**ENDED, "stop_reason": "error"},
        [*EVENTS, ("failed", {"type": "read"})],
    ),
    "cancelled": (
        {**PLANNED, "finished_at": ago(5), "stop_requested": True, "stop_reason": "user"},
        [],
    ),
    "expired": ({**PLANNED, "finished_at": ago(5)}, []),
}


def test_there_is_an_example_for_every_status():
    assert set(RUNS) == set(STATUSES)
    assert {p.stem for p in FIXTURES.glob("*.json")} == {*STATUSES, "running_wallet"}


def get_run(status, waiting_turn=False, **more):
    """Build a run in `status` and fetch it through the API, at the time NOW."""
    fields, events = RUNS[status]
    with patch("django.utils.timezone.now", return_value=NOW):
        run = make_run(
            id=RUN_ID,
            session_id="sess_example",
            message_id="msg_example",
            status=status,
            **fields,
            **more,
        )
        for seq, (type_, args) in enumerate(events, start=1):
            ResearchEvent.objects.create(run=run, seq=seq, type=type_, args=args)
        if waiting_turn:
            turn = states.add_turn(run.id, "c1", [{"role": "user", "content": "Go"}], [], {})
            ResearchRelayTurn.objects.filter(pk=turn.pk).update(id=TURN_ID)
        response = APIClient().post(
            f"/api/v2/research/runs/{RUN_ID}",
            data={"userId": token(expires_at=NOW + timedelta(hours=1))},
            format="json",
        )
    assert response.status_code == 200
    return response.json()


@pytest.mark.django_db
@pytest.mark.parametrize("status", STATUSES)
def test_contract(research_on, status):
    research_on.DEEP_RESEARCH_MAX_COST_USD = Decimal("2")

    expected = json.loads((FIXTURES / f"{status}.json").read_text(encoding="utf-8"))

    assert get_run(status) == expected


@pytest.mark.django_db
def test_contract_of_a_wallet_run(research_on):
    research_on.DEEP_RESEARCH_MAX_COST_USD = Decimal("2")
    research_on.DEEP_RESEARCH_WALLET = "staff"

    expected = json.loads((FIXTURES / "running_wallet.json").read_text(encoding="utf-8"))

    assert get_run("running", waiting_turn=True, provider="wallet", account="Claude") == expected
