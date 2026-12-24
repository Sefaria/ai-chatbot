"""Runs, scripts and a library for the worker tests. All text is made up or public."""

from decimal import Decimal

from asgiref.sync import sync_to_async

from chat.models import ChatSession
from chat.V2.services import save_user_message
from research import states
from research.backends.base import Hit
from research.loop.scripted import ScriptedLoop
from research.models import ResearchRun
from research.tests.helpers import make_run
from research.tests.sefaria_fixtures import backend
from research.worker import Worker

MODEL = "claude-sonnet-4-6"
QUOTE = "מאימתי קורין את שמע בערבין"
POINTS = ["What the Mishnah says", "Who differs"]
STEPS = [
    {"title": t, "points": POINTS} for t in ("When it is said", "How late", "Where they differ")
]
PLAN = [f"{s['title']}\n- {POINTS[0]}\n- {POINTS[1]}" for s in STEPS]  # as a run stores it
ASK = {"tool": "submit_plan", "input": {"language": "en", "question": "Include later codes?"}}
PLANNED = {"tool": "submit_plan", "input": {"language": "en", "plan": STEPS}}
FIND = {"tool": "find", "input": {"query": "evening Shema"}}
READ = {"tool": "read", "input": {"ref": "Berakhot 2a"}}


def finding(text="The Mishnah discusses the time.", ref="Berakhot 2a"):
    return {"heading": "The time", "items": [{"kind": "claim", "text": text, "refs": [ref]}]}


NOTE = {"tool": "note", "input": finding("A noted finding.")}


def submit(quote=QUOTE, **extra):
    item = {"kind": "quote", "text": quote, "ref": "Berakhot 2a:1"}
    report = {
        "title": "The evening Shema",
        "short_answer": [finding()["items"][0]],
        "findings": [finding(), {"heading": "The words", "items": [item]}],
        **extra,
    }
    return {"tool": "submit_report", "input": report}


RESEARCH = [FIND, READ, NOTE, submit()]


def library(base_url=""):
    search, _ = backend()

    async def find(query, *, book="", limit=10):
        return [] if query == "nothing" else [Hit("Berakhot 2a", "From when")]

    search.find = find
    return search


def worker(plan=(PLANNED,), research=RESEARCH) -> Worker:
    return Worker(ScriptedLoop({"plan": list(plan), "research": list(research)}, MODEL), library)


def new_run(status=ResearchRun.Status.PLANNING, **fields) -> ResearchRun:
    """A run as the API leaves it: with its session and the question in chat history."""
    run = make_run(status=status, **fields)
    session = ChatSession.objects.create(session_id=run.session_id, user_id=run.user_id)
    actor = type("A", (), {"to_db_fields": lambda self: {"user_id": run.user_id}})()
    save_user_message(session, actor, run.message_id, f"turn_{run.pk}", run.question)
    return run


def queued(**fields) -> ResearchRun:
    return new_run(ResearchRun.Status.QUEUED, **{"plan": PLAN, **fields})


def reload(run) -> ResearchRun:
    return ResearchRun.objects.get(pk=run.pk)


def press_stop(run):
    """A script step: the person presses Stop now."""
    return {"call": lambda: sync_to_async(states.stop)(run.pk)}


BIG = {"input_tokens": 0, "output_tokens": 100_000}  # 1.5 dollars on this model
ONE_DOLLAR = Decimal("1")
