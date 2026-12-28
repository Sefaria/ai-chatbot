"""Multi-turn eval harness for the Sefaria Library Assistant.

Sends each conversation's user turns, in order, to POST /api/v2/chat/stream of a server
that is ALREADY RUNNING (the runner never starts or stops it), scores every turn (code checks
+ one Haiku judge call) and logs a Braintrust experiment. Every conversation is guarded by a
hard USD spend ledger.

    set -a; . ~/.config/la-p13n/ab-keys.env; set +a
    python -m multiturn.run_multiturn --arm sonnet46-summary --base-url http://127.0.0.1:8771

Run from the `evals/` directory. See README.md.

Token/cost source: the SSE `message` event's `stats` (inputTokens = base + cache_read + cache_creation,
outputTokens, cacheReadTokens, cacheCreationTokens, totalCostUsd incl. guardrail/router/summary calls).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import re
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from multiturn import scorers as sc

HERE = Path(__file__).parent
PROJECT = os.environ.get("BRAINTRUST_PROJECT", "On Site Agent")
DATASET = "la-multiturn-v1"
LEDGER_ENV = "LA_MULTITURN_LEDGER"  # the ledger path comes from --ledger or this variable; there is no default
CAP_USD = 50.0
CAP_OVERRIDE_ENV = "LA_MULTITURN_ALLOW_CAP_ABOVE_50"  # set to "1" to allow a --cap above CAP_USD
# Per-call cost estimates for the guard: spike.md (f) measured $0.10-0.20 per real turn
# (prod average $0.095); use 0.12 per answer call and a small allowance per judge call, each with the 1.5x margin.
TURN_EST_USD = 0.12
JUDGE_EST_USD = 0.004
MARGIN = 1.5
RUNS_DIR = Path.home() / "runs"
_REF_LINK_RE = re.compile(r"sefaria\.org/([^\s)\]\"'<>?#]+)")


class SpendCapError(Exception):
    pass


def check_cap(cap: float) -> None:
    """Refuse a cap above the $50 hard limit unless the override env var is set to 1."""
    if cap > CAP_USD and os.environ.get(CAP_OVERRIDE_ENV) != "1":
        raise SpendCapError(f"cap ${cap:.2f} is above the ${CAP_USD:.0f} limit; set {CAP_OVERRIDE_ENV}=1 to override")


# ---------------------------------------------------------------- ledger

class Ledger:
    """Persistent spend ledger with a hard cap. `guard` is called before every model call and every judge
    call; spend of the conversation in flight is held in `pending` until `add` commits it."""

    def __init__(self, path: Path, cap: float = CAP_USD):
        check_cap(cap)
        self.path, self.cap = Path(path), cap
        self.pending = 0.0
        self._partial: dict | None = None
        if self.path.exists():
            self.data = json.loads(self.path.read_text())
            self.data["cap_usd"] = cap
        else:
            self.data = {"cap_usd": cap, "total_usd": 0.0, "runs": []}
        # A conversation that crashed mid-way left its spend in `partial`: keep it counted.
        stale = self.data.pop("partial", None)
        if stale:
            self.data["runs"].append({**stale, "interrupted": True})
            self._recompute()
            self._write()

    @property
    def total(self) -> float:
        return float(self.data["total_usd"])

    def begin(self, arm: str, conv_id: str) -> None:
        self.pending = 0.0
        self._partial = {"arm": arm, "conversation": conv_id, "answer_cost": 0.0, "judge_cost": 0.0}

    def guard(self, est: float) -> None:
        """Hard stop: raise before a call whose estimate would take the spend past the cap."""
        # `total` already includes the conversation in flight (its spend is folded in by `charge`).
        if self.total + est > self.cap:
            raise SpendCapError(f"total ${self.total:.2f} + estimate ${est:.2f} > cap ${self.cap:.2f}")

    def charge(self, cost: float, kind: str = "answer") -> None:
        """Count the spend and write it to disk now, so a crash cannot lose it."""
        cost = float(cost)
        self.pending += cost
        partial = self._partial or {"arm": "?", "conversation": "?", "answer_cost": 0.0, "judge_cost": 0.0}
        partial[f"{kind}_cost"] = round(partial[f"{kind}_cost"] + cost, 6)
        self._partial = partial
        self.data["partial"] = {**partial, "ts": datetime.now(UTC).isoformat(timespec="seconds")}
        self._recompute()
        self._write()

    def _recompute(self) -> None:
        spent = sum(r["answer_cost"] + r["judge_cost"] for r in self.data["runs"])
        partial = self.data.get("partial")
        if partial:
            spent += partial["answer_cost"] + partial["judge_cost"]
        self.data["total_usd"] = round(spent, 6)

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.data, indent=2))
        os.replace(tmp, self.path)

    def add(self, arm: str, conv_id: str, answer_cost: float, judge_cost: float) -> None:
        """Commit the finished conversation: it replaces the in-flight partial entry."""
        self.data.pop("partial", None)
        self._partial = None
        self.data["runs"].append(
            {
                "arm": arm,
                "conversation": conv_id,
                "answer_cost": round(answer_cost, 6),
                "judge_cost": round(judge_cost, 6),
                "ts": datetime.now(UTC).isoformat(timespec="seconds"),
            }
        )
        self.pending = 0.0
        self._recompute()
        self._write()


# ---------------------------------------------------------------- server client

def make_token(user_id: str, secret: str, ttl_hours: int = 2) -> str:
    """Encrypted userId token, same scheme as server/loadtest/load_test.py."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    exp = (datetime.now(UTC) + timedelta(hours=ttl_hours)).isoformat()
    payload = json.dumps({"id": user_id, "expiration": exp}).encode()
    nonce = os.urandom(12)
    ct = AESGCM(hashlib.sha256(secret.encode()).digest()).encrypt(nonce, payload, None)
    return base64.urlsafe_b64encode(nonce + ct).rstrip(b"=").decode("ascii")


def extract_refs(markdown: str) -> list[str]:
    seen: list[str] = []
    for m in _REF_LINK_RE.finditer(markdown or ""):
        ref = m.group(1).replace("_", " ")
        if ref not in seen:
            seen.append(ref)
    return seen


async def send_turn(client: httpx.AsyncClient, base_url: str, token: str, session_id: str, text: str) -> dict:
    payload = {
        "sessionId": session_id,
        "messageId": f"msg_{uuid.uuid4().hex[:16]}",
        "text": text,
        "userId": token,
        "timestamp": datetime.now().isoformat(),
        "context": {"origin": "eval-multiturn", "locale": "en"},
    }
    t0 = time.monotonic()
    ttft = None
    final = None
    event = None
    async with client.stream("POST", f"{base_url}/api/v2/chat/stream", json=payload) as resp:
        if resp.status_code != 200:
            body = (await resp.aread()).decode(errors="replace")[:300]
            raise RuntimeError(f"HTTP {resp.status_code}: {body}")
        async for line in resp.aiter_lines():
            if line.startswith("event: "):
                event = line[7:].strip()
            elif line.startswith("data: "):
                try:
                    data = json.loads(line[6:])
                except json.JSONDecodeError:
                    continue
                if event == "partial" and ttft is None and data.get("text"):
                    ttft = time.monotonic() - t0
                elif event == "error":
                    raise RuntimeError(f"server error event: {data}")
                elif event == "cancelled":
                    raise RuntimeError("turn cancelled")
                elif event == "message":
                    final = data
    total = time.monotonic() - t0
    if final is None:
        raise RuntimeError("no final message event")
    stats = final.get("stats") or {}
    answer = final.get("markdown") or ""
    return {
        "answer": answer,
        "refs": extract_refs(answer),
        "ttft_s": ttft,
        "latency_s": total,
        "server_latency_ms": stats.get("latencyMs"),
        "input_tokens": stats.get("inputTokens"),  # total incl. cache
        "output_tokens": stats.get("outputTokens"),
        "cache_read_tokens": stats.get("cacheReadTokens"),
        "cache_creation_tokens": stats.get("cacheCreationTokens"),
        "cost_usd": stats.get("totalCostUsd"),
        "trace_id": final.get("traceId"),
        "turn_count": (final.get("session") or {}).get("turnCount"),
    }


# ---------------------------------------------------------------- conversation

async def run_conversation(case: dict, *, arm: str, base_url: str, secret: str, ledger: Ledger,
                           judge_client, http: httpx.AsyncClient, span_factory=None) -> dict:
    turns_def = case["turns"]
    token = make_token(f"eval_mt_{uuid.uuid4().hex[:12]}", secret)
    session_id = f"eval_mt_{uuid.uuid4().hex[:16]}"
    results: list[dict] = []
    answer_cost = judge_cost = 0.0
    error = None
    stopped = None
    ledger.begin(arm, case["id"])
    try:
        for i, td in enumerate(turns_def):
            rec = {"turn": i + 1, "user": td["user"], "expect": {k: v for k, v in td.items() if k != "user"}}
            try:
                ledger.guard(TURN_EST_USD * MARGIN)  # raises SpendCapError before the model call
            except SpendCapError as exc:
                stopped = f"spend cap: {exc}"
                break
            try:
                out = await send_turn(http, base_url, token, session_id, td["user"])
            except Exception as exc:  # noqa: BLE001
                rec.update(error=str(exc), answer="", code_score=None, judge_score=None, quality=None)
                # The server may have spent before failing: charge the estimate so it counts against the cap.
                answer_cost += TURN_EST_USD
                ledger.charge(TURN_EST_USD)
                results.append(rec)
                error = f"turn {i + 1}: {exc}"
                break
            rec.update(out)
            turn_cost = float(out["cost_usd"] if out["cost_usd"] is not None else TURN_EST_USD)
            answer_cost += turn_cost
            ledger.charge(turn_cost)
            code = sc.score_turn_code(out["answer"], rec["expect"])
            rec["checks"], rec["code_score"] = code["checks"], code["score"]
            try:
                ledger.guard(JUDGE_EST_USD * MARGIN)  # raises SpendCapError before the judge call
            except SpendCapError as exc:
                # the answered turn was charged and scored by code: keep it, without a judge score
                rec.update(judge_score=None, judge_reason="not judged: spend cap", judge_cost=0.0)
                rec["quality"] = sc.turn_quality(rec["code_score"], None)
                results.append(rec)
                if span_factory:
                    span_factory(case, rec)
                stopped = f"spend cap: {exc}"
                break
            try:
                j = await asyncio.to_thread(sc.judge_turn, judge_client, results, td["user"], out["answer"], rec["expect"])
            except Exception as exc:  # noqa: BLE001
                j = {"score": 0.0, "reason": f"judge error: {exc}", "cost_usd": 0.0}
            rec.update(judge_score=j["score"], judge_reason=j["reason"], judge_cost=j["cost_usd"])
            judge_cost += j["cost_usd"]
            ledger.charge(j["cost_usd"], "judge")
            rec["quality"] = sc.turn_quality(rec["code_score"], rec["judge_score"])
            results.append(rec)
            if span_factory:
                span_factory(case, rec)
    finally:
        ledger.add(arm, case["id"], answer_cost, judge_cost)
    agg = sc.aggregate_conversation(results)
    must_fail = bool(case.get("must_fail"))
    # A control is meant to fail: it "passes" (a broken scorer) when no turn errored and every code score is 1.0.
    control_passed = must_fail and bool(results) and all(not t.get("error") and t["code_score"] == 1.0 for t in results)
    return {"id": case["id"], "category": case["category"], "turns": results, "aggregate": agg,
            "must_fail": must_fail, "control_passed": control_passed,
            "answer_cost": answer_cost, "judge_cost": judge_cost, "error": error, "ledger_total": ledger.total,
            "stopped": stopped is not None, "stop_reason": stopped}


# ---------------------------------------------------------------- report

def split_controls(convs: list[dict]) -> tuple[list[dict], list[dict]]:
    """(regular conversations, must_fail control conversations)."""
    return [c for c in convs if not c.get("must_fail")], [c for c in convs if c.get("must_fail")]


def summarize(convs: list[dict]) -> dict:
    convs, controls = split_controls(convs)
    turns = [t for c in convs for t in c["turns"] if not t.get("error")]
    def vals(key):
        return [t[key] for t in turns if t.get(key) is not None]
    cr, cc = sum(vals("cache_read_tokens")), sum(vals("cache_creation_tokens"))
    tot_in = sum(vals("input_tokens"))
    uncached = tot_in - cr - cc
    by_cat: dict[str, list[dict]] = {}
    for c in convs:
        by_cat.setdefault(c["category"], []).append(c)
    n_turns = max(len(vals("input_tokens")), 1)  # turns the agent actually ran (guardrail refusals carry no token stats)
    def mean(xs):
        xs = [x for x in xs if x is not None]
        return sum(xs) / len(xs) if xs else None
    return {
        "controls": [{"id": c["id"], "passed": c.get("control_passed", False)} for c in controls],
        "n_conversations": len(convs),
        "n_turns": len(turns),
        "n_errored": sum(1 for c in convs for t in c["turns"] if t.get("error")),
        "n_no_token_stats": sum(1 for t in turns if t.get("input_tokens") is None),
        "quality": mean(t["quality"] for t in turns),
        "followup_quality": mean(t["quality"] for c in convs for t in c["turns"][1:] if not t.get("error")),
        "cost_per_turn": sum(vals("cost_usd")) / max(len(vals("cost_usd")), 1),
        "answer_cost_total": sum(c["answer_cost"] for c in convs),
        "judge_cost_total": sum(c["judge_cost"] for c in convs),
        "latency_median": sc.median(vals("latency_s")),
        "latency_p90": sc.percentile(vals("latency_s"), 0.9),
        "ttft_median": sc.median(vals("ttft_s")),
        "input_tokens_per_turn": tot_in / n_turns,
        "output_tokens_per_turn": sum(vals("output_tokens")) / n_turns,
        "cache_read_ratio": cr / (cr + cc + uncached) if (cr + cc + uncached) else 0.0,
        "categories": {
            cat: {
                "n": len(cs),
                "turns": sum(len(c["turns"]) for c in cs),
                "errored": sum(1 for c in cs for t in c["turns"] if t.get("error")),
                "quality": mean(c["aggregate"]["quality"] for c in cs),
                "followup_quality": mean(c["aggregate"]["followup_quality"] for c in cs),
                "code": mean(c["aggregate"]["code"] for c in cs),
                "judge": mean(c["aggregate"]["judge"] for c in cs),
                "all_code_pass": mean(c["aggregate"]["all_code_pass"] for c in cs),
                "cost": sum(c["answer_cost"] + c["judge_cost"] for c in cs),
            }
            for cat, cs in by_cat.items()
        },
    }


def _f(x, nd=2, pre=""):
    return "n/a" if x is None else f"{pre}{x:.{nd}f}"


def failing_followups(convs: list[dict], k: int = 3) -> list[tuple[dict, dict]]:
    bad = [(c, t) for c in convs for t in c["turns"][1:] if t.get("quality") is not None]
    bad.sort(key=lambda ct: (ct[1]["quality"], -len(ct[1].get("answer", ""))))
    return bad[:k]


def render_report(convs: list[dict], *, arm: str, experiment: str, link: str, ledger_total: float, cap: float = CAP_USD, note: str = "") -> str:
    s = summarize(convs)
    convs = split_controls(convs)[0]
    lines = [
        "---", "type: plan", 'title: "LA multi-turn: eval baseline"', "created: 2026-11-25", "---", "",
        "# LA multi-turn: eval baseline", "",
        f"Arm `{arm}`, experiment `{experiment}`. {s['n_conversations']} conversations, {s['n_turns']} scored turns. {note}".strip(), "",
        "## Headline", "",
        f"- overall quality (mean of per-turn quality, 0-1): {_f(s['quality'])}",
        f"- follow-up turns only (turn 2+): {_f(s['followup_quality'])}",
        f"- cost per turn (server-reported answer cost): {_f(s['cost_per_turn'], 4, '$')}",
        f"- latency per turn: median {_f(s['latency_median'], 1)} s, p90 {_f(s['latency_p90'], 1)} s",
        f"- time to first text chunk: median {_f(s['ttft_median'], 1)} s",
        f"- tokens per turn: input {s['input_tokens_per_turn']:.0f} (incl. cache), output {s['output_tokens_per_turn']:.0f}",
        f"- Braintrust experiment: {link}",
        f"- spend ledger total: ${ledger_total:.2f} of ${cap:.0f} cap (this run: answers ${s['answer_cost_total']:.2f}, judge ${s['judge_cost_total']:.2f})", "",
        f"cache_read_ratio: {s['cache_read_ratio']:.4f}", "",
        "cache_read_ratio = cache_read / (cache_read + cache_creation + uncached input), summed over all turns.", "",
        "## By category", "",
        "| category | conversations | turns | errored turns | quality | follow-up quality | code | judge | convs with all code checks passing | cost |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for cat, v in s["categories"].items():
        lines.append(
            f"| {cat} | {v['n']} | {v['turns']} | {v['errored']} | {_f(v['quality'])} | {_f(v['followup_quality'])} | {_f(v['code'])} | {_f(v['judge'])} | {_f(v['all_code_pass'])} | {_f(v['cost'], 2, '$')} |"
        )
    lines += ["", "## Control case (must fail)", ""]
    if not s["controls"]:
        lines.append("No control case was run.")
    for ctl in s["controls"]:
        if ctl["passed"]:
            lines.append(f"**!!! CONTROL `{ctl['id']}` PASSED. It must fail, so the scorer is broken: do not trust this report. !!!**")
        else:
            lines.append(f"- `{ctl['id']}` failed as required (scorer is sensitive).")
    lines += ["", "## Three failing follow-up turns", ""]
    for c, t in failing_followups(convs):
        failed = [k for k, ok in (t.get("checks") or {}).items() if not ok]
        ans = re.sub(r"\s+", " ", sc.clean_text(t.get("answer", "")))[:300]
        lines += [
            f"**{c['id']} turn {t['turn']}** (quality {_f(t['quality'])}, failed checks: {', '.join(failed) or 'none'})",
            f"- user: {t['user']}",
            f"- answer: {ans}",
            f"- judge: {t.get('judge_reason', '')}", "",
        ]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- main

def load_cases(path: Path, ids: list[str] | None, limit: int | None) -> list[dict]:
    cases = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    if ids:
        cases = [c for c in cases if c["id"] in ids]
    return cases[:limit] if limit else cases


def exit_code(convs: list[dict], stopped: str | None) -> int:
    """2 when a control passed (broken scorer), 3 when the run stopped early (cap or pilot), else 0."""
    if any(c.get("control_passed") for c in convs):
        return 2
    return 3 if stopped else 0


async def main_async(args) -> int:
    secret = os.environ.get("CHATBOT_USER_TOKEN_SECRET", "secret")
    cases = load_cases(Path(args.cases), args.ids.split(",") if args.ids else None, args.limit)
    ledger = Ledger(Path(args.ledger), args.cap)
    date = datetime.now().strftime("%Y-%m-%d")
    experiment = args.experiment or f"la-mt-{args.arm}-{date}"
    print(f"arm={args.arm} cases={len(cases)} turns={sum(len(c['turns']) for c in cases)} ledger=${ledger.total:.2f}/{ledger.cap:.0f}")

    import anthropic

    judge_client = anthropic.Anthropic()
    convs: list[dict] = []
    link = "(braintrust disabled)"
    exp = None
    if not args.no_braintrust:
        import braintrust

        ds = braintrust.init_dataset(PROJECT, name=DATASET)
        for c in load_cases(Path(args.cases), None, None):
            ds.insert(id=c["id"], input={"turns": [t["user"] for t in c["turns"]]},
                      expected={"turns": [{k: v for k, v in t.items() if k != "user"} for t in c["turns"]]},
                      metadata={"category": c["category"]})
        ds.flush()
        exp = braintrust.init(project=PROJECT, experiment=experiment,
                              metadata={"arm": args.arm, "base_url": args.base_url, "dataset": DATASET})

    def log_turn(root, case, rec):
        with root.start_span(name=f"turn-{rec['turn']}", input=rec["user"], output=rec["answer"]) as sp:
            sp.log(
                scores={k: v for k, v in {"code": rec["code_score"], "judge": rec["judge_score"], "quality": rec["quality"]}.items() if v is not None},
                metrics={k: v for k, v in {"ttft_s": rec.get("ttft_s"), "latency_s": rec.get("latency_s"),
                         "cost_usd": rec.get("cost_usd"), "input_tokens": rec.get("input_tokens"),
                         "output_tokens": rec.get("output_tokens"), "cache_read_tokens": rec.get("cache_read_tokens"),
                         "cache_creation_tokens": rec.get("cache_creation_tokens")}.items() if v is not None},
                metadata={"case": case["id"], "category": case["category"], "checks": rec.get("checks"),
                          "judge_reason": rec.get("judge_reason"), "refs": rec.get("refs"), "trace_id": rec.get("trace_id")},
            )

    stopped = None
    async with httpx.AsyncClient(timeout=httpx.Timeout(600.0)) as http:
        for case in cases:  # strictly one conversation at a time
            root = exp.start_span(name=case["id"], input={"turns": [t["user"] for t in case["turns"]]}) if exp is not None else None
            try:
                conv = await run_conversation(
                    case, arm=args.arm, base_url=args.base_url.rstrip("/"), secret=secret, ledger=ledger,
                    judge_client=judge_client, http=http,
                    span_factory=(lambda c, r, root=root: log_turn(root, c, r)) if root else None)
            except SpendCapError as exc:  # raised outside a turn (begin/add): nothing partial to keep
                stopped = f"spend cap: {exc}"
                print("STOP", stopped)
                if root:
                    root.end()
                break
            convs.append(conv)
            a = conv["aggregate"]
            print(f"[{len(convs)}/{len(cases)}] {conv['id']} q={_f(a['quality'])} cost=${conv['answer_cost'] + conv['judge_cost']:.3f} ledger=${ledger.total:.2f}"
                  + (f" ERROR {conv['error']}" if conv["error"] else ""), flush=True)
            if root:
                root.log(output={"answers": [t.get("answer", "") for t in conv["turns"]]},
                         scores={k: v for k, v in a.items() if v is not None},
                         metadata={"id": case["id"], "category": case["category"], "arm": args.arm})
                root.end()
            if conv["stopped"]:
                stopped = conv["stop_reason"]
                print("STOP", stopped)
                break
            if conv["control_passed"]:
                print(f"!!! CONTROL {conv['id']} PASSED: it must fail, the scorer is broken !!!", flush=True)
            if args.pilot_extrapolate and len(convs) == args.pilot_extrapolate:
                n_t = sum(len(c["turns"]) for c in convs)
                per_turn = sum(c["answer_cost"] + c["judge_cost"] for c in convs) / max(n_t, 1)
                all_turns = sum(len(c["turns"]) for c in load_cases(Path(args.cases), None, None))
                proj = per_turn * all_turns
                print(f"PILOT: ${per_turn:.4f}/turn x {all_turns} turns = ${proj:.2f} projected (limit ${args.pilot_limit:.2f})")
                if proj > args.pilot_limit:
                    stopped = f"pilot projection ${proj:.2f} > ${args.pilot_limit:.2f}"
                    break
    if exp is not None:
        link = exp.summarize().experiment_url
        exp.flush()
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    out = RUNS_DIR / f"{experiment}.json"
    out.write_text(json.dumps({"arm": args.arm, "experiment": experiment, "link": link, "stopped": stopped,
                               "ledger_total": ledger.total, "conversations": convs}, ensure_ascii=False, indent=1))
    print(f"results: {out}\nexperiment: {link}\nledger total: ${ledger.total:.2f}")
    if args.report_md and convs:
        Path(args.report_md).write_text(render_report(convs, arm=args.arm, experiment=experiment, link=link,
                                                      ledger_total=ledger.total, cap=ledger.cap, note=f"Stopped early: {stopped}." if stopped else ""))
        print("report:", args.report_md)
    return exit_code(convs, stopped)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--arm", required=True, help="arm name, recorded in the experiment/ledger (the runner never sets the model)")
    p.add_argument("--base-url", required=True, help="e.g. http://127.0.0.1:8771 (a server you started)")
    p.add_argument("--cases", default=str(HERE / "cases.jsonl"))
    p.add_argument("--limit", type=int, help="run only the first N conversations")
    p.add_argument("--ids", help="comma-separated conversation ids")
    p.add_argument("--experiment")
    p.add_argument("--ledger", default=os.environ.get(LEDGER_ENV),
                   help=f"spend ledger JSON path (or set ${LEDGER_ENV}); required")
    p.add_argument("--cap", type=float, default=CAP_USD)
    p.add_argument("--report-md", help="write the baseline-style markdown report here")
    p.add_argument("--server-isolated", action="store_true",
                   help="required: confirms the server was started with CLAUDE_CONFIG_DIR=<empty dir> and CLAUDE_CODE_DISABLE_CLAUDE_MDS=1 (see README)")
    p.add_argument("--no-braintrust", action="store_true", help="skip Braintrust logging (local dry runs)")
    p.add_argument("--pilot-extrapolate", type=int, default=0, help="after N conversations, stop if projected full-run cost exceeds --pilot-limit")
    p.add_argument("--pilot-limit", type=float, default=11.0)
    args = p.parse_args(argv)
    try:
        check_cap(args.cap)
    except SpendCapError as exc:
        p.error(str(exc))
    if not args.ledger:
        p.error(f"--ledger or ${LEDGER_ENV} is required (no default ledger path)")
    if not args.server_isolated:
        p.error("refusing to run: pass --server-isolated to confirm the server's Claude CLI config is isolated "
                "(host-level CLAUDE.md, MCP servers and skills inflate input from ~64k to ~156k tokens per turn); see README")
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
