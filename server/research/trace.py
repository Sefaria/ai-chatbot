"""
The process of a recorded run, for analysis: a ResearchTrace row for each turn of the model,
tool call, compaction of its context and model loop. record.py sends them as child spans.

Only a run that is to be recorded (run.trace) is watched; any other keeps its loop as it is.
Rows are written beside the work and in order: a tool has answered before its row is written,
so neither the writing nor a failure of it can change the research. Writing shares the worker's
database thread, so the database cuts off a statement that stalls, and the end of a loop waits
for its rows only so long.
"""

import asyncio
import copy
import functools
import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from datetime import timedelta

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from . import record
from .budget import price
from .loop.base import Observer, Tool, Usage
from .models import ResearchRun, ResearchTrace

logger = logging.getLogger("chat.research")

# Of a tool's answer: the passages' full text is in ResearchSource.
ANSWER_CHARS = 4000
# Of each statement of a row's writing, a wait for a lock included, and of a flush.
STATEMENT_MS = 2000
FLUSH_SECONDS = 5

# What the searches of the running tool call took (search.together).
_SEARCHES: ContextVar[list | None] = ContextVar("research_searches", default=None)


@contextmanager
def search_timed(name: str):
    """One search: how long it took and, as the caller sets `hits`, what it gave."""
    row, started = {"name": name}, time.monotonic()
    try:
        yield row
    except BaseException as exc:
        row["failed"] = type(exc).__name__  # never its message: it may hold the query
        raise
    finally:
        row["seconds"] = round(time.monotonic() - started, 3)
        if (rows := _SEARCHES.get()) is not None:
            rows.append(row)


def _insert(run_id, row: dict) -> None:
    with transaction.atomic():
        if connection.vendor == "postgresql":  # until the commit
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT set_config('statement_timeout', %s, true)", [str(STATEMENT_MS)]
                )
        # The lock a deletion takes (states.discard): nothing is written after one.
        live = ResearchRun.objects.select_for_update(no_key=True).filter(
            pk=run_id, trace__in=(record.PENDING, record.SENDING, record.SENT)
        )
        last = list(live.exclude(question="").values_list("trace_seq", flat=True))
        if not last:
            return
        ResearchTrace.objects.create(run_id=run_id, seq=last[0] + 1, **row)
        ResearchRun.objects.filter(pk=run_id).update(trace_seq=last[0] + 1)
        # With the row, however late it is: a record already sent is to be sent again
        record.changed(ResearchRun.objects.filter(pk=run_id))


class Trace:
    """Writes the rows of one stage of a run."""

    def __init__(self, run: ResearchRun, stage: str):
        self.run, self.stage = run, stage
        self._last: asyncio.Future | None = None

    def add(self, kind, name, started_at, ended_at, data, tokens=None, cost_usd=None) -> None:
        row = {
            "attempt": self.run.attempt,
            "stage": self.stage,
            "kind": kind,
            "name": (name or "")[:100],
            "started_at": started_at,
            "ended_at": ended_at,
            "data": data,
            "tokens": tokens or {},
            "cost_usd": cost_usd,
        }
        self._last = asyncio.ensure_future(self._write(self._last, row))

    async def _write(self, before: asyncio.Future | None, row: dict) -> None:
        if before:
            await before
        try:
            await sync_to_async(_insert)(self.run.pk, row)
        except Exception as exc:
            # The type only: a database's message can quote the row.
            logger.warning("research run=%s trace error=%s", self.run.pk, type(exc).__name__)

    async def flush(self) -> None:
        """Wait for the rows, but not for long: those still to come are written meanwhile."""
        if not self._last:
            return
        done, _ = await asyncio.wait({self._last}, timeout=FLUSH_SECONDS)
        if not done:
            logger.warning("research run=%s trace error=TimeoutError", self.run.pk)

    def wrap(self, tool: Tool) -> Tool:
        async def run(data: dict):
            started, searches = timezone.now(), []
            token = _SEARCHES.set(searches)
            row = {"input": copy.deepcopy(data)}
            try:
                reply = await tool.run(data)
                row["output"] = reply.text[:ANSWER_CHARS]
                row["output_chars"], row["is_error"] = len(reply.text), reply.is_error
                return reply
            except BaseException as exc:
                row["error"] = type(exc).__name__
                raise
            finally:
                _SEARCHES.reset(token)
                if searches:
                    row["searches"] = searches
                self.add("tool", tool.name, started, timezone.now(), row)

        return replace(tool, run=run)


def _harmless(method):
    """A fault in watching never reaches the loop that is watched."""

    @functools.wraps(method)
    def call(self, *args, **kwargs):
        try:
            method(self, *args, **kwargs)
        except Exception as exc:
            logger.warning("research run=%s trace error=%s", self.trace.run.pk, type(exc).__name__)

    return call


def _cost(model: str, usage: Usage):
    try:
        return price(model, usage)
    except Exception:  # a model with no price
        return None


class _Watch(Observer):
    """What one model loop says of its messages, made into rows."""

    records = True

    def __init__(self, trace: Trace, model: str):
        self.trace, self.model = trace, model
        self.turns: dict[str, dict] = {}  # open ones, by message id
        self.written: set[str] = set()
        self.refusal = ""

    @_harmless
    def message_start(self, message_id, model, usage):
        if message_id in self.written:
            return
        if message_id not in self.turns:
            self._write_turns(list(self.turns))
            now = timezone.now()
            self.turns[message_id] = {
                "started": now,
                "ended": now,
                "model": model,
                "usage": {},
                "stop_reason": None,
                "text": [],
                "thinking": [],
                "tools": [],
                "estimated": False,
            }
        self._count(self.turns[message_id], usage)

    @staticmethod
    def _count(turn: dict, usage: dict | None) -> None:
        turn["usage"] |= {k: v for k, v in (usage or {}).items() if v}

    @_harmless
    def block(self, message_id, kind, value):
        if not (turn := self.turns.get(message_id)) or not value:
            return
        turn["ended"] = timezone.now()
        if kind == "tool":
            name = value["name"].rsplit("__", 1)[-1]  # the CLI names it by its server too
            called = {
                "id": value["id"],
                "name": name,
                "input_hash": record.input_hash(value["input"]),
            }
            turn["tools"].append(called)
        else:
            turn[kind].append(value)

    @_harmless
    def message_end(self, message_id, usage=None, stop_reason=None, estimated=False):
        if turn := self.turns.get(message_id):
            self._count(turn, usage)
            turn["ended"] = timezone.now()
            turn["stop_reason"] = stop_reason or turn["stop_reason"]
            turn["estimated"] = estimated

    @_harmless
    def message_stop(self):
        self._write_turns(list(self.turns))

    @_harmless
    def compacted(self, details, usage):
        ended = timezone.now()
        data = {
            "tokens_before": details.get("pre_tokens"),
            "tokens_after": details.get("post_tokens"),
            "trigger": details.get("trigger"),
            "model": self.model,
        }
        self.trace.add(
            "compaction",
            "compaction",
            ended - timedelta(milliseconds=details.get("duration_ms") or 0),
            ended,
            data,
            _tokens(usage),  # an estimate: the CLI reports none
            _cost(self.model, usage),
        )

    @_harmless
    def refused(self, category):
        self.refusal = category or "unknown"

    @_harmless
    def close(self):
        self._write_turns(list(self.turns))

    def _write_turns(self, ids: list[str]) -> None:
        for message_id in ids:
            turn = self.turns.pop(message_id)
            self.written.add(message_id)
            raw = turn["usage"]
            usage = Usage(
                raw.get("input_tokens") or 0,
                raw.get("output_tokens") or 0,
                raw.get("cache_creation_input_tokens") or 0,
                raw.get("cache_read_input_tokens") or 0,
            )
            if usage == Usage():  # the CLI's own notices
                continue
            tokens = _tokens(usage)
            split = raw.get("cache_creation") or {}
            for name, key in (("5m", "ephemeral_5m"), ("1h", "ephemeral_1h")):
                if f"{key}_input_tokens" in split:
                    tokens[f"cache_write_{name}"] = split[f"{key}_input_tokens"]
            data = {
                "message_id": message_id,
                "model": turn["model"],
                "stop_reason": turn["stop_reason"],
                "text": "".join(turn["text"]),
                "thinking": "".join(turn["thinking"]),
                "tools": turn["tools"],
            }
            if turn["estimated"]:  # cut off: what was written is counted from its length
                data["estimated"] = True
            self.trace.add(
                "turn",
                turn["model"],
                turn["started"],
                turn["ended"],
                data,
                tokens,
                _cost(turn["model"], usage),
            )


def _tokens(usage: Usage) -> dict:
    """Named as run.usage names them."""
    return {
        "input": usage.input_tokens,
        "output": usage.output_tokens,
        "cache_write": usage.cache_creation_tokens,
        "cache_read": usage.cache_read_tokens,
    }


class TracedLoop:
    """A model loop whose messages, tool calls and ending are written."""

    def __init__(self, inner, trace: Trace):
        self.inner, self.trace = inner, trace

    @property
    def model(self) -> str:
        return self.inner.model

    async def run(self, system, prompt, tools, limits, should_stop, on_usage, resume=None):
        watch = _Watch(self.trace, self.model)
        reminders = 0
        if resume:
            on_end = resume.on_end

            def counted():
                nonlocal reminders
                told = on_end()
                reminders += bool(told)
                return told

            resume = replace(resume, on_end=counted)
        run = self.trace.run
        data = {
            "model": self.model,
            "effort": limits.effort or settings.DEEP_RESEARCH_EFFORT,
            "limits": {
                "max_turns": limits.max_turns,
                "max_cost_usd": float(limits.max_cost_usd),
                "seconds": run.limit_seconds,
                "tool_calls": run.limit_tool_calls,
                "run_cost_usd": float(run.limit_cost_usd),
            },
        }
        started = timezone.now()
        try:
            result = await self.inner.run(
                system,
                prompt,
                [self.trace.wrap(tool) for tool in tools],
                replace(limits, observer=watch),
                should_stop,
                on_usage,
                resume,
            )
            data["ended"] = result.ended
            data["provider_cost_usd"] = result.cost_usd
            data["api_status"] = getattr(result, "api_status", None)
            return result
        except BaseException as exc:
            data["ended"], data["error"] = "error", type(exc).__name__
            raise
        finally:
            watch.close()
            data |= {"refusal": watch.refusal, "go_on": reminders}
            self.trace.add("loop", self.model, started, timezone.now(), data)
            await self.trace.flush()


def traced(loop, run: ResearchRun, stage: str):
    """`loop`, watched when the run is to be recorded. Nothing of a wallet run is."""
    recorded = run.trace and run.provider != ResearchRun.WALLET
    return TracedLoop(loop, Trace(run, stage)) if recorded else loop
