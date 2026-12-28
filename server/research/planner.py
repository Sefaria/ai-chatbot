"""
Before the research: the guardrail on what the person writes, and one model call that returns
either one clarifying question or a plan of 3 to 7 steps. It may look into the library first.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from asgiref.sync import async_to_sync
from django.conf import settings

from chat.V2.agent.contracts import MessageContext
from chat.V2.agent.guardrail_gate import DefaultGuardrailGate
from chat.V2.agent.tracing_guard import NOOP_SPAN
from chat.V2.pricing import compute_cost, init_cost_accumulator, reset_cost_accumulator

from .backends.base import SearchBackend, render
from .budget import Budget, UnknownModel
from .loop.base import Limits, ModelLoop, Resume, ShouldStop, Tool, ToolReply
from .models import ResearchRun
from .search import SefariaTools, render_topic
from .serializers import MAX_RUN_TITLE_CHARS
from .tags import tagged

logger = logging.getLogger("chat.research")

PROMPT = Path(__file__).parent / "prompts" / "plan.md"
# Of a plan as proposed; an edited one may hold a step more (serializers.py).
MIN_PLAN_STEPS, MAX_PROPOSED_STEPS = 3, 7
MIN_POINTS, MAX_POINTS = 2, 4
MAX_TITLE_CHARS, MAX_POINT_CHARS = 90, 160
MIN_PHRASES, MAX_PHRASES, MAX_PHRASE_CHARS = 2, 4, 140  # of what the report will contain
MAX_QUESTION_CHARS = 400
PLAN_EFFORT = "medium"
MAX_TURNS = 6  # the looks, the plan, and room to correct a malformed one
MAX_LOOKS = 4
LOOKS_SECONDS = 40  # after this long no new look is taken
LOOK_SECONDS = 8
MAX_LOOK_CHARS = 3000
NO_MORE_LOOKS = "No more looks. Call submit_plan now."
_BULLET = "-–• "
_TITLE_END = " .,;:!?־-–—…"

# The gate logs the reason it blocked, which can restate what was asked.
_silent = logging.getLogger("chat.research.guardrail")
_silent.disabled = True


class Refused(Exception):
    """The guardrail blocked the text; `message` is what the person may be told."""

    def __init__(self, message: str, cost: Decimal):
        super().__init__("not_allowed_question")
        self.message = message
        self.cost = cost


def guard(text: str, context: str = "") -> Decimal:
    """Chat's own guardrail, outside tracing. Returns what the check cost."""
    if compute_cost(settings.GUARDRAIL_MODEL, 0, 0) is None:
        raise UnknownModel(settings.GUARDRAIL_MODEL)
    accumulator = init_cost_accumulator()
    try:
        blocked = async_to_sync(DefaultGuardrailGate(logger=_silent).run_guardrail)(
            bt_span=NOOP_SPAN,
            user_message=text,
            context=MessageContext(summary_text=context or None),
            start_time=time.time(),
        )
    finally:
        reset_cost_accumulator()
    cost = Decimal(str(round(accumulator.total, 6)))
    if blocked:
        raise Refused(blocked.content, cost)
    return cost


@dataclass
class Plan:
    question: str = ""  # a clarifying question, or else
    lines: list[str] = field(default_factory=list)  # a step each
    report: str = ""  # what the report will contain, a phrase a line
    language: str = ""
    title: str = ""


def _schema(may_ask: bool) -> dict:
    properties = {
        "language": {
            "type": "string",
            "enum": ["he", "en"],
            "description": "The language of the person's question.",
        },
        "title": {
            "type": "string",
            "maxLength": MAX_RUN_TITLE_CHARS,
            "description": "Send with a plan: a name for the research in the question's "
            "language, about 60 characters, with no punctuation at the end.",
        },
        "plan": {
            "type": "array",
            "minItems": MIN_PLAN_STEPS,
            "maxItems": MAX_PROPOSED_STEPS,
            "description": "The steps of the research, in the question's language.",
            "items": {
                "type": "object",
                "required": ["title", "points"],
                "properties": {
                    "title": {
                        "type": "string",
                        "maxLength": MAX_TITLE_CHARS,
                        "description": "What this step finds out. Aim for 60 characters.",
                    },
                    "points": {
                        "type": "array",
                        "minItems": MIN_POINTS,
                        "maxItems": MAX_POINTS,
                        "items": {"type": "string", "maxLength": MAX_POINT_CHARS},
                        "description": "Questions or tasks that name the works to read. "
                        "Aim for 110 characters each.",
                    },
                },
            },
        },
        "report": {
            "type": "array",
            "minItems": MIN_PHRASES,
            "maxItems": MAX_PHRASES,
            "items": {"type": "string", "maxLength": MAX_PHRASE_CHARS},
            "description": "Send with a plan: what the finished report will contain, in "
            "short phrases.",
        },
    }
    if may_ask:
        properties["question"] = {
            "type": "string",
            "maxLength": MAX_QUESTION_CHARS,
            "description": "What you need to ask the person before you can plan; "
            "leave it out when you send a plan.",
        }
    return {"type": "object", "properties": properties, "required": ["language"]}


def _title(value) -> str:
    """The title as sent, tidied. Never a reason to refuse a sound plan."""
    title = " ".join(value.split()) if isinstance(value, str) else ""
    if len(title) > MAX_RUN_TITLE_CHARS:
        title = title[: MAX_RUN_TITLE_CHARS + 1].rsplit(" ", 1)[0][:MAX_RUN_TITLE_CHARS]
    return title.rstrip(_TITLE_END)


def _parse(data: dict, may_ask: bool) -> Plan | str:
    """The plan or the question; else what is wrong with the submission.

    A plan wins over a question sent beside it: models repeat the person's question there.
    """
    language = data.get("language")
    question, steps = data.get("question"), data.get("plan")
    if language not in ("he", "en"):
        return 'Set language to "he" or "en".'
    if steps:
        if problem := _plan_problem(steps):
            return problem
        return Plan(
            lines=[_as_line(step) for step in steps],
            report=_report(data.get("report")),
            language=language,
            title=_title(data.get("title")),
        )
    if not question:
        return "You sent neither a plan nor a question."
    if not may_ask:
        return "Your one question was already asked. Send a plan."
    if not isinstance(question, str):
        return "The question is not text."
    if len(question) > MAX_QUESTION_CHARS:
        return f"The question is {len(question)} characters; the most is {MAX_QUESTION_CHARS}."
    return Plan(question=question.strip(), language=language)


def _one(text) -> str:
    """One line of plain words: the stored form gives line breaks and dashes a meaning."""
    return " ".join(text.split()).lstrip(_BULLET) if isinstance(text, str) else ""


def _as_line(step: dict) -> str:
    return "\n".join([_one(step["title"]), *(f"- {_one(p)}" for p in step["points"])])


def _report(phrases) -> str:
    """As much of it as is usable. Never a reason to refuse a sound plan."""
    phrases = phrases if isinstance(phrases, list) else []
    usable = [text[:MAX_PHRASE_CHARS] for text in map(_one, phrases) if text]
    return "\n".join(usable[:MAX_PHRASES])


def _plan_problem(steps) -> str:
    wanted = f"send {MIN_PLAN_STEPS} to {MAX_PROPOSED_STEPS} steps"
    if not isinstance(steps, list):
        return f"The plan must be a list: {wanted}."
    if not MIN_PLAN_STEPS <= len(steps) <= MAX_PROPOSED_STEPS:
        return f"The plan has {len(steps)} steps; {wanted}."
    for number, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            return f"Step {number} is not a title with points."
        title, points = _one(step.get("title")), step.get("points")
        if not title:
            return f"Step {number} has no title."
        if len(title) > MAX_TITLE_CHARS:
            return (
                f"The title of step {number} is {len(title)} characters; "
                f"the most is {MAX_TITLE_CHARS}."
            )
        count = len(points) if isinstance(points, list) else 0
        if not MIN_POINTS <= count <= MAX_POINTS:
            return (
                f"Step {number} has {count} point{'s' * (count != 1)}; "
                f"send {MIN_POINTS} to {MAX_POINTS}."
            )
        for point in map(_one, points):
            if not point:
                return f"A point of step {number} is empty or not text."
            if len(point) > MAX_POINT_CHARS:
                return (
                    f"A point of step {number} is {len(point)} characters; "
                    f"the most is {MAX_POINT_CHARS}."
                )
    return ""


class _Looks:
    """A few quick looks into the library before the plan. They write no step, take nothing
    from the run's tool calls, and never hold the plan up for long."""

    def __init__(self, backend: SearchBackend, run: ResearchRun):
        self.backend, self.language = backend, run.language
        self.sefaria = SefariaTools(run.sefaria_base_url)
        self.taken, self.until = 0, time.monotonic() + LOOKS_SECONDS

    def tools(self) -> list[Tool]:
        def tool(name: str, description: str, field_: str, said: str, action) -> Tool:
            async def call(data: dict) -> ToolReply:
                value = data.get(field_) or ""
                return await self._look(action, value if isinstance(value, str) else "")

            schema = {
                "type": "object",
                "properties": {field_: {"type": "string", "description": said}},
                "required": [],
            }
            return Tool(name, description, schema, call, read_only=True)

        return [
            tool(
                "look_contents",
                "What a category or a book of the library holds: names and refs, not text.",
                "path",
                "A category, a title or a place in a book. Empty lists the top categories.",
                self._contents,
            ),
            tool(
                "look_topic",
                "The Sefaria topic page that best matches a few words, with its main refs.",
                "query",
                "The name of the subject, in a few words.",
                self._topic,
            ),
            tool(
                "look_find",
                "Places in the library that hold a few words, each with a snippet.",
                "query",
                "A few words a passage would hold.",
                self._find,
            ),
        ]

    async def _contents(self, path: str) -> str:
        return render(await self.backend.browse(path))

    async def _topic(self, query: str) -> str:
        topic = await self.sefaria.topic(query, self.language)
        return render_topic(topic) if topic else "No topic matches these words."

    async def _find(self, query: str) -> str:
        return render(await self.backend.find(query))

    async def _look(self, action, value: str) -> ToolReply:
        left = self.until - time.monotonic()
        if self.taken >= MAX_LOOKS or left <= 0:
            return ToolReply(NO_MORE_LOOKS)
        self.taken += 1
        try:
            async with asyncio.timeout(min(LOOK_SECONDS, left)):
                return ToolReply((await action(value))[:MAX_LOOK_CHARS])
        except Exception as exc:
            # The type only: messages of HTTP errors hold the query or the ref.
            logger.warning("research look error=%s", type(exc).__name__)
            return ToolReply("This look got no answer. Plan without it.", is_error=True)


def _task(run: ResearchRun) -> str:
    parts = [tagged("question", run.question)]
    if run.clarification:
        answer = run.answer or "(they skipped the question)"
        asked = f"You asked: {run.clarification}\nTheir answer: {answer}"
        parts.append(tagged("clarification", asked))
        parts.append("Do not ask again. Submit the plan.")
    return "\n\n".join(parts)


async def make_plan(
    run: ResearchRun,
    loop: ModelLoop,
    budget: Budget,
    should_stop: ShouldStop,
    backend: SearchBackend | None = None,
) -> Plan | None:
    """None when the model gave neither a usable question nor a usable plan, or was stopped."""
    may_ask = not run.clarification  # one question at most
    accepted: list[Plan] = []

    async def submit(data: dict) -> ToolReply:
        if accepted:
            return ToolReply("Already submitted.")
        plan = _parse(data, may_ask)
        if isinstance(plan, Plan):
            accepted.append(plan)
            return ToolReply("Accepted. Write nothing more.")
        return ToolReply(f"Not accepted. {plan}", is_error=True)

    looks = _Looks(backend, run) if backend else None
    tools = looks.tools() if looks else []
    said = (
        "Hand in the plan, or the one question you must ask before you can plan. Calling it "
        "ends your work."
    )
    tools.append(Tool("submit_plan", said, _schema(may_ask), submit))

    async def again() -> str:
        return _task(run)

    try:
        result = await loop.run(
            PROMPT.read_text(encoding="utf-8"),
            _task(run),
            tools,
            Limits(MAX_TURNS, budget.remaining, PLAN_EFFORT),
            lambda: bool(accepted) or should_stop(),
            budget.on_usage,
            Resume(again=again),
        )
    finally:
        if looks:
            await looks.sefaria.close()
    await budget.reconcile(result.cost_usd)
    return accepted[0] if accepted else None
