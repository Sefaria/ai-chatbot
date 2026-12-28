"""The addresses a wallet run's page uses, and the turns kept for it."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.management import call_command
from django.db import connection, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from research import limits, record, states
from research.models import ResearchRelayTurn, ResearchRun, ResearchTrace, ResearchWorker
from research.tests import wallet_fixtures as fx
from research.tests.helpers import OTHER_ID, STAFF_ID, make_run, token

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def wallet_on(research_on):
    research_on.DEEP_RESEARCH_WALLET = "staff"
    research_on.DEEP_RESEARCH_WALLET_MAX_ACTIVE_RUNS = 1
    return research_on


def post(path, user=STAFF_ID, **body):
    data = {"userId": token(user), **body}
    return APIClient().post(f"/api/v2/research/{path}", data, format="json")


def wallet_run(**fields):
    values = {"status": "running", "provider": "wallet", "account": "Claude", **fields}
    return make_run(**values)


def add_turn(run, conversation=fx.CONVERSATION, messages=fx.MESSAGES):
    turn = states.add_turn(run.id, conversation, messages, fx.TOOLS, fx.OPTIONS)
    if not ResearchRelayTurn.objects.filter(pk=fx.TURN_ID).exists():
        ResearchRelayTurn.objects.filter(pk=turn.pk).update(id=fx.TURN_ID)
        turn = ResearchRelayTurn.objects.get(pk=fx.TURN_ID)
    return turn


def take(run, user=STAFF_ID, **body):
    return post(f"runs/{run.id}/turn", user, **{**fx.TAKE_TURN, **body})


def alive(run, client=fx.CLIENT_ID, user=STAFF_ID):
    return post(f"runs/{run.id}/turn/alive", user, clientId=client)


def reply(run, body=fx.ANSWER, user=STAFF_ID, **changes):
    return post(f"runs/{run.id}/turn/answer", user, **{**body, **changes})


def quiet(run, seconds):
    seen = timezone.now() - timedelta(seconds=seconds)
    ResearchRun.objects.filter(pk=run.pk).update(page_seen_at=seen)


def error_of(response):
    return response.status_code, response.json()


def all_calls(run, user=STAFF_ID):
    return [take(run, user), alive(run, user=user), reply(run, user=user)]


def test_each_message_is_as_the_fixtures_show():
    run = wallet_run(status="queued")
    assert take(run).json() == fx.NO_TURN
    ResearchRun.objects.filter(pk=run.pk).update(status="running")
    add_turn(run)

    assert alive(run).json() == fx.ALIVE
    assert take(run).json() == fx.TURN
    assert post(f"runs/{run.id}").json()["relay"] == fx.RELAY

    answered = reply(run)
    assert answered.status_code == 200
    assert answered.json()["relay"] is None
    turn = ResearchRelayTurn.objects.get(pk=fx.TURN_ID)
    assert turn.state == "answered"
    message = {k: v for k, v in fx.ANSWER["response"]["message"].items() if k != "role"}
    assert turn.response == {**fx.ANSWER["response"], "message": message}
    assert turn.error is None


def test_an_error_is_stored():
    run = wallet_run()
    add_turn(run)
    take(run)

    assert reply(run, fx.ANSWER_ERROR).status_code == 200
    assert ResearchRelayTurn.objects.get().error == fx.ANSWER_ERROR["error"]


def test_only_new_messages_are_sent():
    run = wallet_run()
    add_turn(run)
    take(run)
    reply(run)
    second = add_turn(run, messages=fx.NEXT_MESSAGES)

    body = take(run, conversation=fx.CONVERSATION, have=2).json()["turn"]

    assert (body["id"], body["seq"], body["from"]) == (str(second.id), 2, 2)
    assert body["messages"] == fx.NEXT_MESSAGES


def test_reload_gets_the_whole_conversation_again():
    run = wallet_run()
    add_turn(run)
    take(run)

    again = take(run).json()["turn"]  # the same tab, with nothing held

    assert again == fx.TURN["turn"]
    assert reply(run).status_code == 200


def test_a_new_conversation_starts_over():
    run = wallet_run()
    add_turn(run)
    second = add_turn(run, conversation="another", messages=fx.NEXT_MESSAGES)

    body = take(run, conversation=fx.CONVERSATION, have=2).json()["turn"]

    assert (body["from"], body["messages"], body["seq"]) == (0, fx.NEXT_MESSAGES, 2)
    assert list(ResearchRelayTurn.objects.values_list("pk", flat=True)) == [second.pk]


def test_not_staff_when_open_to_all(wallet_on):
    wallet_on.DEEP_RESEARCH_MODE = "all"
    run = wallet_run(user=OTHER_ID)
    add_turn(run)

    for response in all_calls(run, OTHER_ID):
        assert error_of(response) == fx.ERRORS["not staff, or the setting is off"]
    assert "wallet" not in post("capability", OTHER_ID).json()
    assert "relay" not in post(f"runs/{run.id}", OTHER_ID).json()
    planned = make_run(user=OTHER_ID, status="plan_ready", plan=["a"])
    started = post(f"runs/{planned.id}/start", OTHER_ID, **fx.START)
    assert started.status_code == 404
    assert ResearchRun.objects.get(pk=planned.pk).status == "plan_ready"


def test_setting_off(wallet_on):
    wallet_on.DEEP_RESEARCH_WALLET = "off"
    run = wallet_run()
    add_turn(run)

    for response in all_calls(run):
        assert error_of(response) == fx.ERRORS["not staff, or the setting is off"]
    assert post(f"runs/{run.id}/turn").status_code == 404  # whatever the body holds
    assert "wallet" not in post("capability").json()
    shown = post(f"runs/{run.id}").json()
    assert not {"provider", "account", "relay"} & set(shown)
    planned = make_run(status="plan_ready", plan=["a"])
    assert post(f"runs/{planned.id}/start", **fx.START).status_code == 404


def test_capability_tells_of_a_wallet_worker_only():
    ResearchWorker.objects.create(worker_id="w", seen_at=timezone.now(), kind="wallet")

    body = post("capability").json()

    assert {"wallet": body["wallet"]} == fx.CAPABILITY_EXTRA
    assert body["available"] is False


def test_other_person(wallet_on):
    wallet_on.DEEP_RESEARCH_STAFF_USER_IDS = [STAFF_ID, OTHER_ID]
    run = wallet_run()
    add_turn(run)
    take(run)

    for response in all_calls(run, OTHER_ID):
        assert error_of(response) == fx.ERRORS["no such run, or another's"]
    assert ResearchRelayTurn.objects.get().state == "claimed"

    theirs = wallet_run(user=OTHER_ID, status="queued")
    ResearchRun.objects.filter(pk=theirs.pk).update(status="running")
    assert reply(theirs, user=OTHER_ID).status_code == 409  # my turn under their run


def test_answered_twice():
    run = wallet_run()
    add_turn(run)
    take(run)
    reply(run)

    second = reply(run, fx.ANSWER_ERROR)

    assert error_of(second) == fx.ERRORS["not a wallet run, or the turn is no longer waiting"]
    assert ResearchRelayTurn.objects.get().error is None


def test_a_turn_not_taken_cannot_be_answered():
    run = wallet_run()
    add_turn(run)

    assert reply(run).status_code == 409


def test_two_tabs():
    run = wallet_run()
    add_turn(run)
    take(run)
    other = "tab-other-one"

    held = fx.ERRORS["another tab holds the run"]
    assert error_of(take(run, clientId=other)) == held
    assert error_of(alive(run, other)) == held
    assert error_of(reply(run, clientId=other)) == held

    quiet(run, 60)
    assert take(run, clientId=other).status_code == 409
    quiet(run, 91)
    assert take(run, clientId=other).status_code == 200
    assert error_of(reply(run)) == held  # the first tab lost the turn
    assert reply(run, clientId=other).status_code == 200


@pytest.mark.parametrize(
    "change",
    [
        {"message": {"content": "x" * 500_001}},
        {"message": {"content": "", "toolCalls": [fx.NEXT_MESSAGES[0]["toolCalls"][0]] * 65}},
        {
            "message": {
                "content": "",
                "toolCalls": [{"id": "1", "name": "n", "arguments": {"q": "x" * 200_001}}],
            }
        },
        {"message": {"content": "a\x00b"}},
        {
            "message": {
                "content": "",
                "toolCalls": [{"id": "1", "name": "n", "arguments": {"q": "a\x00b"}}],
            }
        },
    ],
    ids=["text", "calls", "arguments", "zero", "zero_argument"],
)
def test_too_large_or_unstorable(change):
    run = wallet_run()
    add_turn(run)
    take(run)

    response = reply(run, response={**fx.ANSWER["response"], **change})

    assert response.status_code == 400
    assert ResearchRelayTurn.objects.get().state == "claimed"


def test_one_of_response_or_error():
    run = wallet_run()
    add_turn(run)
    take(run)

    assert reply(run, error=fx.ANSWER_ERROR["error"]).status_code == 400
    assert (
        post(f"runs/{run.id}/turn/answer", clientId=fx.CLIENT_ID, turn=fx.TURN_ID).status_code
        == 400
    )


@pytest.mark.parametrize(
    "start, end",
    [
        ("running", "done"),
        ("running", "partial"),
        ("running", "failed"),
        ("stopping", "stopped"),
    ],
)
def test_turns_deleted_at_every_end(start, end):
    run = wallet_run()
    add_turn(run)
    ResearchRun.objects.filter(pk=run.pk).update(status=start)

    states.move(run.id, end)

    assert not ResearchRelayTurn.objects.exists()


def test_turns_deleted_at_every_end_by_discard_and_purge():
    run = wallet_run()
    add_turn(run)
    states.discard(run.id)
    assert not ResearchRelayTurn.objects.exists()

    run = wallet_run()
    add_turn(run)
    ResearchRun.objects.filter(pk=run.pk).update(created_at=timezone.now() - timedelta(days=999))
    call_command("purge_research")
    assert not ResearchRelayTurn.objects.exists()


def test_stop_takes_no_more_answers():
    run = wallet_run()
    add_turn(run)
    take(run)
    states.stop(run.id)

    assert reply(run).status_code == 409
    assert take(run).json()["turn"] is None
    assert alive(run).json() == {"status": "stopping", "turn": str(fx.TURN_ID)}
    with pytest.raises(states.WrongState):
        add_turn(run)


@pytest.mark.parametrize("end", ["done", "discarded"])
def test_late_answer_after_delete(end):
    run = wallet_run()
    add_turn(run)
    take(run)
    if end == "done":
        states.move(run.id, "done")
        assert reply(run).status_code == 409
        assert take(run).json() == {"status": "done", "account": "Claude", "turn": None}
    else:
        states.discard(run.id)
        assert reply(run).status_code == 404
    with pytest.raises(states.WrongState):
        add_turn(run)
    assert not ResearchRelayTurn.objects.exists()


def test_a_normal_run_has_no_turns():
    run = make_run(status="running")

    for response in all_calls(run):
        assert error_of(response) == fx.ERRORS["not a wallet run, or the turn is no longer waiting"]
    assert not {"provider", "account", "relay"} & set(post(f"runs/{run.id}").json())


def planned(**fields):
    return make_run(status="plan_ready", plan=["a"], **fields)


def start(run, **body):
    return post(f"runs/{run.id}/start", **body)


def test_start_stores_the_account():
    run = planned(model="claude-opus-5-6")

    body = start(run, **fx.START).json()

    assert (body["status"], body["provider"], body["account"], body["relay"]) == (
        "queued",
        "wallet",
        "Claude",
        None,
    )
    run.refresh_from_db()
    assert run.model == ""
    assert run.page_seen_at is not None


@pytest.mark.parametrize(
    "body",
    [
        {"provider": "wallet"},
        {"provider": "wallet", "account": "Auto"},
        {"provider": "other", "account": "Claude"},
        {"account": "Claude"},
    ],
)
def test_start_refuses_a_wrong_account(body):
    run = planned()

    assert start(run, **body).status_code == 400
    assert ResearchRun.objects.get(pk=run.pk).status == "plan_ready"


def test_wallet_does_not_block_normal(wallet_on):
    wallet_on.DEEP_RESEARCH_SITE_COST_PER_DAY_USD = Decimal("4")
    first, second = planned(), planned()
    assert start(first, **fx.START).status_code == 200
    assert start(second, **fx.START).json() == {"error": "busy"}

    # Two normal runs fit beside it: it holds no slot and reserves no dollars
    assert start(planned()).status_code == 200
    assert start(planned()).status_code == 200
    assert start(planned()).status_code == 429


def test_normal_runs_do_not_block_a_wallet_run():
    assert start(planned()).status_code == 200
    assert start(planned()).status_code == 200

    assert start(planned(), **fx.START).status_code == 200


def test_start_clears_recording(recording):
    run = planned(trace=record.PENDING, trace_seq=1)
    now = timezone.now()
    ResearchTrace.objects.create(
        run=run, seq=1, attempt=1, stage="plan", kind="turn", name="m", started_at=now, ended_at=now
    )

    assert start(run, **fx.START).status_code == 200

    run.refresh_from_db()
    assert (run.trace, run.trace_seq) == ("", 0)
    assert not run.trace_rows.exists()


def test_page_gone_after_the_wait():
    run = wallet_run(started_at=timezone.now() - timedelta(seconds=900))
    assert limits.page_gone(run.id)
    alive(run)
    assert not limits.page_gone(run.id)
    quiet(run, 299)
    assert not limits.page_gone(run.id)
    quiet(run, 301)
    assert limits.page_gone(run.id)


@pytest.mark.skipif(connection.vendor != "postgresql", reason="the database's own defaults")
def test_old_code_insert_and_cascade():
    """Previews share one database: older code knows neither the columns nor the table."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_name FROM information_schema.columns WHERE column_default IS NOT NULL "
            "AND ((table_name = 'research_researchrun' AND column_name IN "
            "('provider', 'account', 'page_client')) "
            "OR (table_name = 'research_researchworker' AND column_name = 'kind'))"
        )
        assert sorted(row[0] for row in cursor.fetchall()) == [
            "account",
            "kind",
            "page_client",
            "provider",
        ]
    add_turn(wallet_run())

    with connection.cursor() as cursor, transaction.atomic():
        cursor.execute("DELETE FROM research_researchrun")  # as older code's cascade ends
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")

    assert not ResearchRelayTurn.objects.exists()
