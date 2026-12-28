"""
A ModelLoop whose model turns are answered by the person's own AI account, through their page.

Each turn is stored (states.add_turn), the page takes it and posts the answer, and the tools
it asks for run here. The waiting is asleep on the event loop, so the worker's heartbeat
goes on. Everything the page sends is untrusted.

LoopResult.ended may also be one of states.PAGE_GONE, WALLET_LIMIT and WALLET_ERROR.
"""

import asyncio
import json
import logging
import uuid

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import Error as DatabaseError
from jsonschema.exceptions import best_match
from jsonschema.validators import validator_for

from .. import limits as run_limits
from .. import states
from ..budget import TokenBudget
from ..models import ResearchRelayTurn, ResearchRun
from .base import (
    Limits,
    LoopResult,
    OnUsage,
    Resume,
    ShouldStop,
    Stopped,
    Tool,
    Usage,
    unless_stopped,
)

logger = logging.getLogger("chat.research")

# The wallet's error codes that mean the account's limit is reached
_LIMIT_CODES = ("site_daily_limit", "account_limit")
FULL_REPLY = (
    "The conversation has reached its size limit, so no more research can be done. Call "
    "submit_report now with what you have."
)
CHARS_PER_TOKEN = 4  # for a count of our own, when the account reports none
MAX_PROBLEM_CHARS = 500  # of what is wrong with a tool's input: it can quote the whole input


class _Ended(Exception):
    """The loop is over; the argument is LoopResult.ended."""


def _size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False))


def _usage(response: dict, sent: int) -> Usage:
    """The tokens of one answer. `sent`: the characters of its request, for when the account
    says nothing, so that the run's token limit holds anyway."""
    if said := response.get("usage"):
        cached = min(said.get("cachedInputTokens", 0), said["inputTokens"])
        return Usage(said["inputTokens"] - cached, said["outputTokens"], 0, cached)
    return Usage(sent // CHARS_PER_TOKEN, _size(response["message"]) // CHARS_PER_TOKEN)


async def _call(spec: Tool | None, arguments: dict, should_stop: ShouldStop) -> tuple[str, bool]:
    """What a tool answers, and whether it failed."""
    if not spec:
        return "There is no such tool.", True
    if wrong := best_match(validator_for(spec.schema)(spec.schema).iter_errors(arguments)):
        said = f"Invalid input at {wrong.json_path}: {wrong.message[:MAX_PROBLEM_CHARS]}"
        return said, True
    try:
        reply = await unless_stopped(spec.run(arguments), should_stop)
    except (Stopped, DatabaseError):
        raise
    except Exception as exc:
        logger.warning("research relay tool=%s error=%s", spec.name, type(exc).__name__)
        return "The tool failed.", True
    return reply.text, reply.is_error


class RelayLoop:
    model = ""  # the person's account chooses it

    def __init__(self, run_id, account: str, budget: TokenBudget):
        """`account`: the providerName named at the start. No other may answer."""
        self.run_id, self.account, self.budget = run_id, account, budget

    async def run(
        self,
        system: str,
        prompt: str,
        tools: list[Tool],
        limits: Limits,
        should_stop: ShouldStop,
        on_usage: OnUsage,
        resume: Resume | None = None,
    ) -> LoopResult:
        by_name = {t.name: t for t in tools}
        offered = [
            {"name": t.name, "description": t.description, "inputSchema": t.schema} for t in tools
        ]
        options = {
            "maxTokens": settings.DEEP_RESEARCH_WALLET_MAX_OUTPUT_TOKENS,
            "toolChoice": "auto",
        }
        conversation = uuid.uuid4().hex  # a new start: the page sends none of what it holds
        messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
        sent, text, total = 0, "", Usage()
        try:
            for _ in range(limits.max_turns):
                if should_stop():
                    raise Stopped
                if self.budget.used_up:
                    raise _Ended(states.WALLET_LIMIT)
                turn = await self._add(conversation, messages[sent:], offered, options)
                sent = len(messages)
                response = await self._answer(turn, should_stop)
                used = _usage(response, _size(messages) + _size(offered))
                total = Usage(
                    total.input_tokens + used.input_tokens,
                    total.output_tokens + used.output_tokens,
                    0,
                    total.cache_read_tokens + used.cache_read_tokens,
                )
                await on_usage(str(turn.pk), response["model"] or self.account, used)
                if response["provider"] != self.account:
                    logger.warning("research run=%s another account answered", self.run_id)
                    raise _Ended(states.WALLET_ERROR)
                if response["finishReason"] == "contentFilter":
                    raise _Ended(states.WALLET_ERROR)

                said = response["message"]
                text = said["content"] or text
                calls = said.get("toolCalls") or []
                answer = {"role": "assistant", "content": said["content"]}
                if calls:
                    answer["toolCalls"] = calls
                messages.append(answer)
                if not calls:
                    told = resume.on_end() if resume and not should_stop() else None
                    if not told:
                        return LoopResult(text, "end_turn", total)
                    messages.append({"role": "user", "content": told})
                    continue

                was_full = self.budget.full
                for call in calls:
                    if should_stop():
                        raise Stopped
                    # A full budget refuses the research tools; notes and the report go on
                    self._measure(messages)
                    spec = by_name.get(call["name"])
                    reply, failed = await _call(spec, call["arguments"], should_stop)
                    messages.append(
                        {
                            "role": "tool",
                            "toolCallId": call["id"],
                            "name": call["name"],
                            "content": f"Error: {reply}" if failed else reply,
                        }
                    )
                self._measure(messages)
                if self.budget.full and not was_full:
                    messages.append({"role": "user", "content": FULL_REPLY})
        except Stopped:
            return LoopResult(text, "stopped", total)
        except _Ended as end:
            return LoopResult(text, str(end), total)
        return LoopResult(text, "max_turns", total)

    def _measure(self, messages: list) -> None:
        """Note on the budget that the conversation reached its size limit."""
        limit = settings.DEEP_RESEARCH_WALLET_MAX_CONVERSATION_CHARS
        self.budget.full = self.budget.full or _size(messages) >= limit

    async def _add(
        self, conversation: str, added: list, tools: list, options: dict
    ) -> ResearchRelayTurn:
        try:
            return await sync_to_async(states.add_turn)(
                self.run_id, conversation, added, tools, options
            )
        except (states.WrongState, ResearchRun.DoesNotExist):
            raise Stopped from None

    async def _answer(self, turn: ResearchRelayTurn, should_stop: ShouldStop) -> dict:
        """Wait for the page's answer to `turn`: the response, or the loop ends."""
        rows = ResearchRelayTurn.objects.filter(pk=turn.pk).values("state", "response", "error")
        try:
            while True:
                row = await sync_to_async(rows.first)()
                # Gone or cancelled: the run ended, was deleted or has another worker
                if not row or row["state"] == ResearchRelayTurn.State.CANCELLED:
                    raise Stopped
                if row["state"] == ResearchRelayTurn.State.ANSWERED:
                    break
                if should_stop():
                    raise Stopped
                if await sync_to_async(run_limits.page_gone)(self.run_id):
                    raise _Ended(states.PAGE_GONE)
                pause = asyncio.sleep(settings.DEEP_RESEARCH_POLL_SECONDS)
                await unless_stopped(pause, should_stop)
        except (Stopped, _Ended):
            await sync_to_async(states.cancel_turns)(self.run_id)
            raise
        if error := row["error"]:
            logger.warning("research run=%s wallet error=%s", self.run_id, error["code"])
            limit = error["code"] in _LIMIT_CODES
            raise _Ended(states.WALLET_LIMIT if limit else states.WALLET_ERROR)
        return row["response"]
