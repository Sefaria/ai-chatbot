"""
Before the research: the guardrail on what the person writes, and one model call that returns
either one clarifying question or a plan of 3 to 5 lines.
"""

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

from .budget import Budget, UnknownModel
from .loop.base import Limits, ModelLoop, ShouldStop, Tool, ToolReply
from .models import ResearchRun
from .serializers import MAX_PLAN_LINE_CHARS, MAX_PLAN_LINES, MAX_RUN_TITLE_CHARS

PROMPT = Path(__file__).parent / "prompts" / "plan.md"
MIN_PLAN_LINES = 3
MAX_TURNS = 3  # one call, and room to correct a malformed one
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
    lines: list[str] = field(default_factory=list)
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
            "language, at most 60 characters, with no punctuation at the end.",
        },
        "plan": {
            "type": "array",
            "items": {"type": "string", "maxLength": MAX_PLAN_LINE_CHARS},
            "description": "Each line names one thing to look for, in about 60 characters "
            "or less, in the question's language.",
            "minItems": MIN_PLAN_LINES,
            "maxItems": MAX_PLAN_LINES,
        },
    }
    if may_ask:
        properties["question"] = {
            "type": "string",
            "maxLength": MAX_PLAN_LINE_CHARS * 2,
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
    question, lines = data.get("question"), data.get("plan")
    if language not in ("he", "en"):
        return 'Set language to "he" or "en".'
    if lines:
        if problem := _plan_problem(lines):
            return problem
        return Plan(
            lines=[x.strip() for x in lines], language=language, title=_title(data.get("title"))
        )
    if not question:
        return "You sent neither a plan nor a question."
    if not may_ask:
        return "Your one question was already asked. Send a plan."
    if not isinstance(question, str):
        return "The question is not text."
    if len(question) > MAX_PLAN_LINE_CHARS * 2:
        return f"The question is {len(question)} characters; the most is {MAX_PLAN_LINE_CHARS * 2}."
    return Plan(question=question.strip(), language=language)


def _plan_problem(lines) -> str:
    wanted = f"send {MIN_PLAN_LINES} to {MAX_PLAN_LINES} short lines"
    if not isinstance(lines, list):
        return f"The plan must be a list: {wanted}."
    if not MIN_PLAN_LINES <= len(lines) <= MAX_PLAN_LINES:
        return f"The plan has {len(lines)} lines; {wanted}."
    for number, line in enumerate(lines, start=1):
        if not isinstance(line, str):
            return f"Plan line {number} is not text."
        if not line.strip():
            return f"Plan line {number} is empty."
        if len(line.strip()) > MAX_PLAN_LINE_CHARS:
            return (
                f"Plan line {number} is {len(line.strip())} characters; "
                f"the most is {MAX_PLAN_LINE_CHARS}."
            )
    return ""


def _task(run: ResearchRun) -> str:
    parts = [f"Question:\n{run.question}"]
    if run.clarification:
        parts.append(f"You asked: {run.clarification}")
        answer = run.answer or "(they skipped the question)"
        parts.append(f"Their answer: {answer}\nDo not ask again. Submit the plan.")
    return "\n\n".join(parts)


async def make_plan(
    run: ResearchRun, loop: ModelLoop, budget: Budget, should_stop: ShouldStop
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

    result = await loop.run(
        PROMPT.read_text(encoding="utf-8"),
        _task(run),
        [Tool("submit_plan", "Hand in the question or the plan.", _schema(may_ask), submit)],
        Limits(MAX_TURNS, budget.remaining),
        lambda: bool(accepted) or should_stop(),
        budget.on_usage,
    )
    await budget.reconcile(result.cost_usd)
    return accepted[0] if accepted else None
