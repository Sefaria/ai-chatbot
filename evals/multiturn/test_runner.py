"""Unit tests for the spend cap and the ledger path in run_multiturn.py. Stubs only: no network, no model call."""

import asyncio
import json

import pytest

from multiturn import run_multiturn as rm
from multiturn import scorers as sc


def test_guard_raises_when_estimate_passes_cap(tmp_path):
    led = rm.Ledger(tmp_path / "l.json", cap=1.0)
    led.guard(0.5)
    with pytest.raises(rm.SpendCapError):
        led.guard(1.01)


def test_guard_counts_pending_spend(tmp_path):
    led = rm.Ledger(tmp_path / "l.json", cap=1.0)
    led.charge(0.9)
    with pytest.raises(rm.SpendCapError):
        led.guard(0.2)


def test_default_cap_is_fifty():
    assert rm.CAP_USD == 50.0


def test_add_commits_pending_and_persists(tmp_path):
    path = tmp_path / "sub" / "l.json"
    led = rm.Ledger(path)
    led.charge(0.3)
    led.add("arm", "c1", 0.2, 0.1)
    assert led.pending == 0.0
    assert json.loads(path.read_text())["total_usd"] == pytest.approx(0.3)
    assert rm.Ledger(path).total == pytest.approx(0.3)


def _run_conv(led, monkeypatch, case, cost=0.4):
    calls = {"model": 0, "judge": 0}

    async def fake_send(http, base_url, token, session_id, text):
        calls["model"] += 1
        return {"answer": "ok", "cost_usd": cost, "input_tokens": 1}

    def fake_judge(client, history, user, answer, expect):
        calls["judge"] += 1
        return {"score": 1.0, "reason": "", "cost_usd": 0.0}

    monkeypatch.setattr(rm, "send_turn", fake_send)
    monkeypatch.setattr(sc, "judge_turn", fake_judge)
    coro = rm.run_conversation(case, arm="a", base_url="x", secret="s", ledger=led, judge_client=None, http=None)
    return calls, coro


def test_cap_stops_before_the_next_model_call(tmp_path, monkeypatch):
    led = rm.Ledger(tmp_path / "l.json", cap=0.5)
    case = {"id": "c", "category": "x", "turns": [{"user": f"q{i}"} for i in range(5)]}
    calls, coro = _run_conv(led, monkeypatch, case, cost=0.4)
    conv = asyncio.run(coro)
    # the judge of turn 1 runs (0.4 + 0.006 <= 0.5); the second model call is refused (0.4 + 0.18 > 0.5)
    assert calls == {"model": 1, "judge": 1}
    assert conv["stopped"] is True and len(conv["turns"]) == 1  # the answered turn is kept
    assert json.loads((tmp_path / "l.json").read_text())["total_usd"] == pytest.approx(0.4)


def test_cap_stops_before_the_judge_call(tmp_path, monkeypatch):
    led = rm.Ledger(tmp_path / "l.json", cap=0.405)
    case = {"id": "c", "category": "x", "turns": [{"user": "q"}]}
    calls, coro = _run_conv(led, monkeypatch, case, cost=0.4)
    conv = asyncio.run(coro)
    assert calls == {"model": 1, "judge": 0}
    assert conv["stopped"] is True and len(conv["turns"]) == 1
    assert conv["turns"][0]["judge_score"] is None


def test_ledger_path_comes_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv(rm.LEDGER_ENV, str(tmp_path / "env.json"))
    seen = {}

    async def fake_main(args):
        seen["ledger"] = args.ledger
        return 0

    monkeypatch.setattr(rm, "main_async", fake_main)
    assert rm.main(["--arm", "a", "--base-url", "http://x", "--server-isolated"]) == 0
    assert seen["ledger"] == str(tmp_path / "env.json")


def test_ledger_cli_arg_wins_over_env(monkeypatch, tmp_path):
    monkeypatch.setenv(rm.LEDGER_ENV, str(tmp_path / "env.json"))
    seen = {}

    async def fake_main(args):
        seen["ledger"] = args.ledger
        return 0

    monkeypatch.setattr(rm, "main_async", fake_main)
    rm.main(["--arm", "a", "--base-url", "http://x", "--server-isolated", "--ledger", str(tmp_path / "cli.json")])
    assert seen["ledger"] == str(tmp_path / "cli.json")


def test_ledger_path_required(monkeypatch):
    monkeypatch.delenv(rm.LEDGER_ENV, raising=False)
    with pytest.raises(SystemExit):
        rm.main(["--arm", "a", "--base-url", "http://x", "--server-isolated"])


def test_cases_have_long_directives_and_a_must_fail_control():
    cases = {c["id"]: c for c in rm.load_cases(rm.HERE / "cases.jsonl", None, None)}
    for cid in ("dir-01-one-paragraph", "dir-02-keep-brief", "dir-03-hebrew", "dir-05-under-100"):
        assert len(cases[cid]["turns"]) >= 6
    ctl = cases["ctl-03-must-fail"]
    assert ctl["must_fail"] is True
    code = sc.score_turn_code("The Shema is a prayer.", {k: v for k, v in ctl["turns"][0].items() if k != "user"})
    assert code["score"] == 0.0


def test_spend_is_on_disk_after_every_call_not_only_at_conversation_end(tmp_path, monkeypatch):
    path = tmp_path / "l.json"
    led = rm.Ledger(path, cap=50.0)
    seen = []

    async def fake_send(http, base_url, token, session_id, text):
        return {"answer": "ok", "cost_usd": 0.4, "input_tokens": 1}

    def fake_judge(client, history, user, answer, expect):
        # the answer call of this turn must already be persisted when the judge runs
        seen.append(json.loads(path.read_text())["total_usd"])
        if len(seen) == 2:
            raise KeyboardInterrupt  # simulate a crash mid-conversation, before ledger.add
        return {"score": 1.0, "reason": "", "cost_usd": 0.01}

    monkeypatch.setattr(rm, "send_turn", fake_send)
    monkeypatch.setattr(sc, "judge_turn", fake_judge)
    case = {"id": "c", "category": "x", "turns": [{"user": "q1"}, {"user": "q2"}]}
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(rm.run_conversation(case, arm="a", base_url="x", secret="s", ledger=led, judge_client=None, http=None))
    assert seen[0] == pytest.approx(0.4)
    # a fresh process counts the crashed conversation's spend: 0.4 + 0.01 + 0.4
    assert json.loads(path.read_text())["total_usd"] == pytest.approx(0.81)
    assert rm.Ledger(path).total == pytest.approx(0.81)


def test_crashed_spend_still_counts_against_the_cap(tmp_path):
    path = tmp_path / "l.json"
    led = rm.Ledger(path, cap=1.0)
    led.begin("a", "c")
    led.charge(0.95)  # crash here: no add()
    fresh = rm.Ledger(path, cap=1.0)
    with pytest.raises(rm.SpendCapError):
        fresh.guard(0.1)


def test_cap_above_fifty_is_refused_without_override(tmp_path, monkeypatch):
    monkeypatch.delenv(rm.CAP_OVERRIDE_ENV, raising=False)
    with pytest.raises(rm.SpendCapError):
        rm.Ledger(tmp_path / "l.json", cap=50.01)
    with pytest.raises(SystemExit):
        rm.main(["--arm", "a", "--base-url", "http://x", "--server-isolated", "--ledger", str(tmp_path / "l.json"), "--cap", "75"])
    monkeypatch.setenv(rm.CAP_OVERRIDE_ENV, "1")
    assert rm.Ledger(tmp_path / "l2.json", cap=75).cap == 75


def _conv(cid, must_fail, code_score, quality=1.0):
    t = {"turn": 1, "user": "q", "answer": "a", "code_score": code_score, "judge_score": 1.0, "quality": quality, "checks": {}}
    return {"id": cid, "category": "control" if must_fail else "k", "turns": [t], "must_fail": must_fail,
            "control_passed": must_fail and code_score == 1.0,
            "aggregate": {"quality": quality, "followup_quality": None, "code": code_score, "judge": 1.0, "all_code_pass": 1.0},
            "answer_cost": 0.1, "judge_cost": 0.0}


def test_control_listed_separately_and_excluded_from_headline():
    convs = [_conv("real", False, 1.0), _conv("ctl", True, 0.0, quality=0.0)]
    s = rm.summarize(convs)
    assert s["n_conversations"] == 1 and s["quality"] == 1.0
    assert s["controls"] == [{"id": "ctl", "passed": False}]
    md = rm.render_report(convs, arm="a", experiment="e", link="l", ledger_total=0.2)
    assert "## Control case (must fail)" in md and "failed as required" in md
    assert "| control |" not in md


def test_control_that_passes_is_flagged_loudly():
    convs = [_conv("real", False, 1.0), _conv("ctl", True, 1.0)]
    md = rm.render_report(convs, arm="a", experiment="e", link="l", ledger_total=0.2)
    assert "CONTROL `ctl` PASSED" in md and "scorer is broken" in md


def test_run_conversation_marks_a_passing_control(tmp_path, monkeypatch):
    led = rm.Ledger(tmp_path / "l.json")
    case = {"id": "ctl", "category": "control", "must_fail": True, "turns": [{"user": "q", "must_mention": ["ok"]}]}
    calls, coro = _run_conv(led, monkeypatch, case, cost=0.01)
    conv = asyncio.run(coro)
    assert conv["must_fail"] is True and conv["control_passed"] is True


def test_failed_turn_is_charged_to_the_ledger(tmp_path, monkeypatch):
    led = rm.Ledger(tmp_path / "l.json", cap=5.0)

    async def boom(*a, **k):
        raise RuntimeError("timeout")

    monkeypatch.setattr(rm, "send_turn", boom)
    case = {"id": "c", "category": "x", "turns": [{"user": "q"}]}
    conv = asyncio.run(rm.run_conversation(case, arm="a", base_url="x", secret="s", ledger=led, judge_client=None, http=None))
    assert conv["error"]
    assert led.total == pytest.approx(rm.TURN_EST_USD)


def test_guard_does_not_double_count_inflight_spend(tmp_path):
    led = rm.Ledger(tmp_path / "l.json", cap=0.5)
    led.begin("a", "c")
    led.charge(0.4)
    led.guard(0.05)  # 0.4 + 0.05 <= 0.5; double counting would refuse it
    with pytest.raises(rm.SpendCapError):
        led.guard(0.11)


def test_exit_code_is_nonzero_on_any_stop():
    assert rm.exit_code([], None) == 0
    assert rm.exit_code([], "spend cap: x") == 3
    assert rm.exit_code([], "pilot projection") == 3
    assert rm.exit_code([{"control_passed": True}], "spend cap: x") == 2


def test_errored_turn_has_no_scores_so_headline_and_categories_agree(tmp_path, monkeypatch):
    led = rm.Ledger(tmp_path / "l.json", cap=5.0)

    async def boom(*a, **k):
        raise RuntimeError("timeout")

    monkeypatch.setattr(rm, "send_turn", boom)
    case = {"id": "c", "category": "x", "turns": [{"user": "q"}]}
    bad = asyncio.run(rm.run_conversation(case, arm="a", base_url="x", secret="s", ledger=led, judge_client=None, http=None))
    t = bad["turns"][0]
    assert t["quality"] is None and t["code_score"] is None and t["judge_score"] is None
    good = {"id": "g", "category": "x", "turns": [{"turn": 1, "answer": "ok", "code_score": 1.0, "judge_score": 1.0,
                                                    "quality": 1.0, "input_tokens": 1, "cost_usd": 0.1}],
            "aggregate": sc.aggregate_conversation([{"code_score": 1.0, "judge_score": 1.0, "quality": 1.0}]),
            "answer_cost": 0.1, "judge_cost": 0.0, "error": None}
    summary = rm.summarize([good, bad])
    assert summary["quality"] == 1.0
    assert summary["categories"]["x"]["quality"] == 1.0  # the errored turn is not a 0.0
    assert summary["n_errored"] == 1


def test_partial_conversation_is_returned_and_main_loop_keeps_it(tmp_path, monkeypatch):
    led = rm.Ledger(tmp_path / "l.json", cap=0.5)
    case = {"id": "c", "category": "x", "turns": [{"user": f"q{i}"} for i in range(3)]}
    _, coro = _run_conv(led, monkeypatch, case, cost=0.4)
    conv = asyncio.run(coro)
    assert conv["stopped"] is True and conv["stop_reason"].startswith("spend cap")
    assert conv["answer_cost"] == pytest.approx(0.4)
    assert led.total == pytest.approx(0.4)
