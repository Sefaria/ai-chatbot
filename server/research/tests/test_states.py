"""Every legal and illegal status move, and that Stop beats a later result."""

import threading

import pytest
from django.db import connection

from research import states
from research.models import ResearchRun
from research.tests.helpers import make_run

S = ResearchRun.Status

# Written out here, not imported, so a change to the table has to be made twice.
LEGAL = {
    ("planning", "needs_answer"),
    ("planning", "plan_ready"),
    ("planning", "failed"),
    ("planning", "cancelled"),
    ("needs_answer", "planning"),
    ("needs_answer", "cancelled"),
    ("needs_answer", "expired"),
    ("plan_ready", "queued"),
    ("plan_ready", "cancelled"),
    ("plan_ready", "expired"),
    ("queued", "running"),
    ("queued", "cancelled"),
    ("queued", "failed"),
    ("running", "done"),
    ("running", "partial"),
    ("running", "failed"),
    ("running", "stopping"),
    ("stopping", "stopped"),
}
# A result that arrives after Stop is recorded as stopped.
STOP_WINS = {("stopping", "done"), ("stopping", "partial"), ("stopping", "failed")}
ALL_PAIRS = [(a, b) for a in S.values for b in S.values]


@pytest.mark.django_db
@pytest.mark.parametrize("start,target", ALL_PAIRS)
def test_every_move(start, target):
    run = make_run(status=start)

    if (start, target) in LEGAL:
        assert states.move(run.id, target).status == target
    elif (start, target) in STOP_WINS:
        moved = states.move(run.id, target)
        assert (moved.status, moved.stop_reason) == ("stopped", "user")
    else:
        with pytest.raises(states.WrongState):
            states.move(run.id, target)
        run.refresh_from_db()
        assert run.status == start


@pytest.mark.django_db
@pytest.mark.parametrize(
    "start,result",
    [
        ("planning", "cancelled"),
        ("needs_answer", "cancelled"),
        ("plan_ready", "cancelled"),
        ("queued", "cancelled"),
        ("running", "stopping"),
        ("stopping", "stopping"),
        ("stopped", "stopped"),
        ("cancelled", "cancelled"),
    ],
)
def test_stop(start, result):
    run = make_run(status=start)

    assert states.stop(run.id).status == result


@pytest.mark.django_db
@pytest.mark.parametrize("start", ["done", "partial", "failed", "expired"])
def test_stop_after_the_end_is_wrong_state(start):
    run = make_run(status=start)

    with pytest.raises(states.WrongState):
        states.stop(run.id)


@pytest.mark.django_db
def test_timestamps_and_lease():
    run = make_run(status="queued")

    running = states.move(run.id, "running", lease_owner="worker-a")
    assert running.started_at and not running.finished_at

    done = states.move(run.id, "done")
    assert done.finished_at >= done.started_at
    assert done.lease_owner == ""
    assert done.lease_expires_at is None


@pytest.mark.django_db(transaction=True)
def test_stop_racing_a_result_never_ends_done_after_a_successful_stop():
    """Two threads on Postgres: whichever locks the row first, the other sees its result."""
    for _ in range(10):
        run = make_run(status="running")
        barrier = threading.Barrier(2)
        outcomes = {}

        def attempt(name, action, run_id=run.id, barrier=barrier, outcomes=outcomes):
            try:
                barrier.wait()
                outcomes[name] = action(run_id).status
            except states.WrongState:
                outcomes[name] = "wrong_state"
            finally:
                connection.close()

        threads = [
            threading.Thread(target=attempt, args=("stop", states.stop)),
            threading.Thread(target=attempt, args=("finish", lambda i: states.move(i, "done"))),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        run.refresh_from_db()
        assert (outcomes["stop"], outcomes["finish"], run.status) in (
            ("stopping", "stopped", "stopped"),
            ("wrong_state", "done", "done"),
        )
