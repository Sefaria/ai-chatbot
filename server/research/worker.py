"""
The worker: claims one run at a time, plans it or researches it, and ends it with something
true: done, partial, stopped or failed.

A claim is a lease that a heartbeat renews. A run whose lease ran out is taken up once more
from its ledger and notes, within its original limits; after a second crash it ends with what
was checked. A stop beats any result that arrives after it.

A run on the person's own AI account is taken by a worker of its own (`wallet=True`), so that
it never holds up another. Its research has no model of ours to fall back on. A normal worker
takes one only while the setting is off, and ends it without a model.
"""

import asyncio
import contextlib
import logging
import threading
import time
import uuid
from datetime import timedelta
from decimal import Decimal

from asgiref.sync import async_to_sync, sync_to_async
from django.conf import settings
from django.db import Error as DatabaseError
from django.db import close_old_connections, connections, transaction
from django.db.models import F, Q
from django.utils import timezone

from chat.models import ChatMessage, ChatSession, ConversationSummary

from . import lead, record, states
from .agent import ResearchAgent, add_event
from .backends import backend_factory as chosen_backend
from .budget import Budget, TokenBudget
from .ledger import Ledger
from .loop.base import LoopResult, ModelLoop, Usage
from .loop.relay import RelayLoop
from .models import ResearchRun, ResearchWorker
from .planner import make_plan
from .report import Report, parse_finding, partial, to_markdown
from .search import self_check
from .trace import traced

logger = logging.getLogger("chat.research")

S = ResearchRun.Status
MAX_ATTEMPTS = 2  # the first try and one resume
# How often the library is asked whether it is there. Under DEEP_RESEARCH_WORKER_STALE_SECONDS.
BACKEND_CHECK_SECONDS = 15
MEANING_RECHECK_SECONDS = 600  # while search by meaning is not ok
RECORD_SECONDS = 30  # between looks for ended runs to record
REPORT_KIND = "research_report"  # ChatMessage.message_kind of a saved report
_WORKABLE = (S.PLANNING, S.QUEUED, S.RUNNING, S.STOPPING)
_FAILED_TEXT = {
    "en": "The research could not be completed.",
    "he": "לא ניתן היה להשלים את המחקר.",
}
_SUMMARY_CHARS = 1500
_WALLET_ENDS = (states.PAGE_GONE, states.WALLET_LIMIT, states.WALLET_ERROR)


def _model_of(run: ResearchRun) -> str:
    """The model of ours that led the run; "" when the person's account did the research."""
    if run.provider == ResearchRun.WALLET:
        return ""
    return run.model or settings.DEEP_RESEARCH_MODEL


class Watch:
    """While a run is worked on: renews the lease and notices what should end the work."""

    def __init__(self, worker: "Worker", run: ResearchRun, budget: Budget):
        self.worker, self.run, self.budget = worker, run, budget
        self.reason: str | None = None  # "stop", "lost", "shutdown" or a limit
        self.deadline: float | None = None  # monotonic, for planning

    def should_stop(self) -> bool:
        if not self.reason:
            if self.worker.shutting_down:
                self.reason = "shutdown"
            elif self.deadline and time.monotonic() > self.deadline:
                self.reason = "time_limit"
            else:
                self.reason = self.budget.exceeded()
        return self.reason is not None

    def beat(self) -> None:
        self.worker.heartbeat()
        row = ResearchRun.objects.filter(pk=self.run.pk, lease_owner=self.worker.id)
        status = row.values_list("status", flat=True).first()
        if status is None:  # another worker has it, or a stop ended it
            current = ResearchRun.objects.filter(pk=self.run.pk).values_list("status", flat=True)
            self.reason = "stop" if current.first() == S.CANCELLED else "lost"
            return
        row.update(**self.worker.lease())
        if status == S.STOPPING:
            self.reason = "stop"

    async def keep(self) -> None:
        while True:
            try:
                await sync_to_async(self.beat)()
            except DatabaseError as exc:
                logger.warning(
                    "research run=%s heartbeat error=%s", self.run.id, type(exc).__name__
                )
                await sync_to_async(close_old_connections)()
            await asyncio.sleep(settings.DEEP_RESEARCH_POLL_SECONDS)

    @contextlib.asynccontextmanager
    async def watching(self):
        await sync_to_async(self.beat)()
        task = asyncio.create_task(self.keep())
        try:
            yield self
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


class Worker:
    def __init__(self, loop: ModelLoop | None, backend_factory=None, wallet: bool = False):
        """`backend_factory` makes a run's library from its base URL. One with a check()
        says when there is none to research in; by default the settings choose it.

        A `wallet` worker takes only the runs on the person's own account, and needs no `loop`.
        """
        self.wallet = wallet
        self.id = f"worker-{uuid.uuid4().hex[:12]}"
        self.loop = loop
        self.backend_factory = backend_factory or chosen_backend()
        self.shutting_down = False
        self._unavailable: str | None = None  # why the library could not be used
        self._checked_at: float | None = None
        self.meaning = ""  # the last check of search by meaning
        self._meaning_at: float | None = None
        self._meaning_checked = None
        self.recorder: threading.Thread | None = None
        self._recorded_at: float | None = None

    def record_in_background(self) -> None:
        """Send the records of ended runs (record.py) beside the work, never in its way.
        Not from the wallet worker: its own runs have none, and the normal worker sends the rest."""
        if self.wallet:
            return
        now = time.monotonic()
        if (self._recorded_at is not None and now - self._recorded_at < RECORD_SECONDS) or (
            self.recorder and self.recorder.is_alive()
        ):
            return
        self._recorded_at = now
        self.recorder = threading.Thread(target=self._record, daemon=True)
        self.recorder.start()

    def _record(self) -> None:
        try:
            record.sweep()
        except Exception as exc:
            logger.warning("research %s record error=%s", self.id, type(exc).__name__)
        finally:
            connections.close_all()  # this thread's own

    def check_meaning(self) -> None:
        """See that search by meaning works here: once, then now and then while it does not."""
        now = time.monotonic()
        if self.meaning == "ok" or (
            self._meaning_at is not None and now - self._meaning_at < MEANING_RECHECK_SECONDS
        ):
            return
        self.meaning, seconds = async_to_sync(self_check)()
        self._meaning_at, self._meaning_checked = now, timezone.now()
        level = logging.INFO if self.meaning == "ok" else logging.WARNING
        logger.log(level, "research semantic check=%s seconds=%.1f", self.meaning, seconds)

    def ready(self) -> bool:
        """Whether there is a library to research in. While there is none this worker does
        not count as available, and takes no run that needs one."""
        check = getattr(self.backend_factory, "check", None)
        if check is None:
            return True
        now = time.monotonic()
        if self._checked_at is None or now - self._checked_at >= BACKEND_CHECK_SECONDS:
            why = async_to_sync(check)()
            if why and why != self._unavailable:
                logger.warning("research %s unavailable: %s", self.id, why)
            elif self._unavailable and not why:
                logger.info("research %s available again", self.id)
            self._unavailable, self._checked_at = why, now
        return self._unavailable is None

    def shutdown(self, *args) -> None:
        """SIGTERM: give the current run back and exit."""
        self.shutting_down = True

    def heartbeat(self) -> None:
        row = {"seen_at": timezone.now(), "kind": ResearchRun.WALLET if self.wallet else ""}
        if self.meaning:
            row |= {"meaning_check": self.meaning, "meaning_checked_at": self._meaning_checked}
        ResearchWorker.objects.update_or_create(worker_id=self.id, defaults=row)

    def lease(self) -> dict:
        now = timezone.now()
        until = now + timedelta(seconds=settings.DEEP_RESEARCH_LEASE_SECONDS)
        return {"heartbeat_at": now, "lease_expires_at": until}

    def run_forever(self) -> None:
        logger.info("research %s started", self.id)
        while not self.shutting_down:
            try:
                self.check_meaning()
                self.record_in_background()
                if not self.run_once():
                    time.sleep(settings.DEEP_RESEARCH_POLL_SECONDS)
            except Exception as exc:
                # A database that went away, above all. The lease covers the run meanwhile.
                logger.error("research %s error=%s", self.id, type(exc).__name__)
                close_old_connections()
                time.sleep(settings.DEEP_RESEARCH_POLL_SECONDS)
        ResearchWorker.objects.filter(worker_id=self.id).delete()
        logger.info("research %s stopped", self.id)

    def run_once(self) -> bool:
        """Work on the oldest waiting run. False when there is none."""
        ready = self.ready()
        if ready:
            self.heartbeat()
        else:
            ResearchWorker.objects.filter(worker_id=self.id).delete()
        self.expire()
        # Ending a stopped run needs no library.
        run = self.claim(_WORKABLE if ready else (S.STOPPING,))
        if run:
            async_to_sync(self.process)(run)
        return run is not None

    def expire(self) -> None:
        """Questions and plans nobody came back to."""
        since = timezone.now() - timedelta(hours=settings.DEEP_RESEARCH_PLAN_TTL_HOURS)
        waiting = ResearchRun.objects.filter(
            status__in=(S.NEEDS_ANSWER, S.PLAN_READY), updated_at__lt=since
        )
        for run_id in list(waiting.values_list("id", flat=True)):
            with contextlib.suppress(states.WrongState):
                states.move(run_id, S.EXPIRED)

    def _takes(self) -> Q:
        """Which runs are this worker's."""
        theirs = Q(provider=ResearchRun.WALLET)
        if self.wallet:
            return theirs
        # With the setting off no wallet worker may be there, so any worker ends them
        return ~theirs if settings.DEEP_RESEARCH_WALLET == "staff" else Q()

    @transaction.atomic
    def claim(self, statuses: tuple = _WORKABLE) -> ResearchRun | None:
        free = Q(lease_expires_at__isnull=True) | Q(lease_expires_at__lt=timezone.now())
        run = (
            ResearchRun.objects.select_for_update(skip_locked=True)
            .filter(free, self._takes(), status__in=statuses)
            .order_by("created_at")
            .first()
        )
        if not run:
            return None
        if run.status == S.QUEUED:
            run = states.move(run.id, S.RUNNING)
        run.lease_owner, run.attempt = self.id, run.attempt + 1
        for name, value in self.lease().items():
            setattr(run, name, value)
        run.save(update_fields=["lease_owner", "attempt", "heartbeat_at", "lease_expires_at"])
        logger.info("research run=%s claimed status=%s attempt=%s", run.id, run.status, run.attempt)
        return run

    def give_back(self, run: ResearchRun) -> None:
        """A shutdown is not a crash: the next worker starts with the same attempts left."""
        ResearchRun.objects.filter(pk=run.pk, lease_owner=self.id).update(
            lease_owner="", lease_expires_at=None, attempt=F("attempt") - 1
        )
        logger.info("research run=%s given back", run.id)

    def _loop_for(self, run: ResearchRun, budget: Budget, stage: str) -> ModelLoop:
        """The loop of the run's lead model; which another takes over if it refuses. Each is
        watched when the run is recorded (trace.py).

        The research of a wallet run has the person's account and nothing else."""
        if stage == "research" and run.provider == ResearchRun.WALLET:
            return RelayLoop(run.pk, run.account, budget)
        if not run.model:
            return traced(self.loop, run, stage)
        loop = traced(self.loop.with_model(run.model), run, stage)
        other = lead.other(run.model)

        async def fell_back(cost_usd: float | None) -> None:
            await budget.reconcile(cost_usd)  # its caller reconciles the second loop only
            run.model_fallback_from, run.model = run.model, other
            rows = ResearchRun.objects.filter(pk=run.pk)
            await sync_to_async(rows.update)(
                model=run.model, model_fallback_from=run.model_fallback_from
            )

        second = traced(self.loop.with_model(other), run, stage)
        return lead.FallbackLoop(loop, second, fell_back, on_status="opus" in run.model)

    async def process(self, run: ResearchRun) -> None:
        if run.status == S.PLANNING:
            await self._plan(run)
        else:
            await self._research(run)

    async def _plan(self, run: ResearchRun) -> None:
        budget = Budget(run)
        watch = Watch(self, run, budget)
        watch.deadline = time.monotonic() + settings.DEEP_RESEARCH_PLAN_SECONDS
        plan = None
        backend = None  # for the planner's looks
        if run.attempt <= MAX_ATTEMPTS and not budget.exceeded():
            try:
                backend = self.backend_factory(run.sefaria_base_url)
                async with watch.watching():
                    plan = await make_plan(
                        run,
                        self._loop_for(run, budget, "plan"),
                        budget,
                        watch.should_stop,
                        backend,
                    )
            except DatabaseError:
                raise
            except Exception as exc:
                logger.error("research run=%s planning error=%s", run.id, type(exc).__name__)
            finally:
                if backend:
                    await backend.close()
        if watch.reason == "shutdown" and not plan:
            await sync_to_async(self.give_back)(run)
        elif watch.reason not in ("stop", "lost"):
            await sync_to_async(self._finish_plan)(run, plan)

    @transaction.atomic
    def _finish_plan(self, run: ResearchRun, plan) -> None:
        if not self._still_mine(run, (S.PLANNING,)):
            return
        free = {"lease_owner": "", "lease_expires_at": None, "attempt": 0}
        if not plan:
            states.move(run.id, S.FAILED, stop_reason="error")
            self._save_message(run, None)
        elif plan.question:
            states.move(
                run.id, S.NEEDS_ANSWER, clarification=plan.question, language=plan.language, **free
            )
        else:
            states.move(
                run.id,
                S.PLAN_READY,
                plan=plan.lines,
                plan_report=plan.report,
                plan_proposed=plan.lines,
                title=plan.title,
                language=plan.language,
                **free,
            )

    async def _research(self, run: ResearchRun) -> None:
        wallet = run.provider == ResearchRun.WALLET
        budget = TokenBudget(run) if wallet else Budget(run)
        watch = Watch(self, run, budget)
        backend = self.backend_factory(run.sefaria_base_url)
        agent = ResearchAgent(run, backend, self._loop_for(run, budget, "research"), budget)
        off = wallet and settings.DEEP_RESEARCH_WALLET != "staff"
        # With the setting off the account may not be asked: the run ends as if it could not answer
        result = LoopResult("", states.WALLET_ERROR, Usage()) if off else None
        try:
            # A third claim means two crashes: end with what there is, without a model.
            again = run.attempt <= MAX_ATTEMPTS and not budget.exceeded()
            if run.status == S.RUNNING and again and not off:
                try:
                    async with watch.watching():
                        if not watch.should_stop():
                            result = await agent.research(watch.should_stop)
                except DatabaseError:
                    raise
                except Exception as exc:
                    logger.error("research run=%s error=%s", run.id, type(exc).__name__)
        finally:
            await backend.close()

        if watch.reason == "lost":
            logger.warning("research run=%s lease lost", run.id)
        elif watch.reason == "shutdown" and not agent.report:
            await sync_to_async(self.give_back)(run)
        else:
            await sync_to_async(self._finish)(run, agent, self._limit(agent, budget, result, watch))

    @staticmethod
    def _limit(
        agent: ResearchAgent, budget: Budget, result: LoopResult | None, watch: Watch
    ) -> str | None:
        """The limit this run ran into, if any."""
        if agent.report:  # it was handed in: only a refused research call cut it short
            return agent.limit_hit
        if watch.reason in ("time_limit", "cost_limit"):
            return watch.reason
        if result and result.ended in _WALLET_ENDS:
            return result.ended
        ended = {"max_turns": "tool_limit", "budget": "cost_limit"}
        return agent.limit_hit or (result and ended.get(result.ended)) or budget.exceeded()

    def _still_mine(self, run: ResearchRun, statuses: tuple) -> bool:
        """Lock the run; False when its result is no longer wanted from this worker."""
        row = ResearchRun.objects.select_for_update().get(pk=run.pk)
        run.status, run.cost_usd = row.status, row.cost_usd
        return row.lease_owner == self.id and row.status in statuses

    @transaction.atomic
    def _finish(self, run: ResearchRun, agent: ResearchAgent, limit: str | None) -> None:
        if not self._still_mine(run, (S.RUNNING, S.STOPPING)):
            if run.status == S.CANCELLED:  # deleted while it ran: drop what was written since
                states.discard(run.pk)
            return
        ledger = Ledger(run)
        report, draft = agent.report, agent.draft
        notes = [parse_finding(note) for note in run.notes]
        # What a partial report says of itself: an account or a page that went is no limit
        why = "failed" if limit in (states.PAGE_GONE, states.WALLET_ERROR) else "limit"

        if run.status == S.STOPPING and draft:  # checked before the stop
            to, reason, report = S.STOPPED, "user", draft
            report.partial, report.partial_reason = True, "stopped"
        elif run.status == S.STOPPING:
            to, reason, report = S.STOPPED, "user", partial(ledger, notes, "stopped")
        elif report:
            to, reason = (S.PARTIAL, limit) if limit else (S.DONE, "")
            report.partial, report.partial_reason = bool(limit), why if limit else None
        elif draft:  # never handed in: shown, and the run is not done
            to, reason, report = S.PARTIAL, limit or "error", draft
            report.partial, report.partial_reason = True, why if limit else "failed"
        elif limit in _WALLET_ENDS and not ledger.count():
            to, reason, report = S.FAILED, limit, None
        elif limit:
            to, reason, report = S.PARTIAL, limit, partial(ledger, notes, why)
        elif ledger.count():
            to, reason, report = S.PARTIAL, "error", partial(ledger, notes, "failed")
        else:
            to, reason, report = S.FAILED, "error", None

        if report:
            # Kept on the report: the setting can change after it is saved
            if getattr(agent.backend, "is_pageindex", False):
                report.stats["pageindex"] = True
            report.stats.update({k: v for k, v in lead.told(run).items() if v})
            add_event(run.id, "write")
        message_id = self._save_message(run, report)
        states.move(
            run.id,
            to,
            stop_reason=reason,
            report=report.to_dict() if report else None,
            report_message_id=message_id if report else "",
        )
        logger.info(
            "research run=%s end=%s reason=%s model=%s sources=%s tools=%s cost=%.4f seconds=%s",
            run.id,
            to,
            reason,
            _model_of(run) or run.provider,
            ledger.count(),
            run.tool_calls,
            run.cost_usd,
            int((timezone.now() - run.started_at).total_seconds()),
        )

    def _save_message(self, run: ResearchRun, report: Report | None) -> str:
        """The report, or word of the failure, as an answer in the conversation."""
        session = ChatSession.objects.select_for_update().get(session_id=run.session_id)
        question = ChatMessage.objects.filter(
            message_id=run.question_message_id, session_id=run.session_id
        ).first()
        message = ChatMessage.objects.create(
            message_id=ChatMessage.generate_message_id(),
            session_id=run.session_id,
            # The session's owner now, not at the time the run was created.
            user_id=session.user_id,
            turn_id=question.turn_id if question else "",
            role=ChatMessage.Role.ASSISTANT,
            content=to_markdown(report)
            if report
            else _FAILED_TEXT.get(run.language, _FAILED_TEXT["en"]),
            message_kind=REPORT_KIND,
            status=ChatMessage.Status.SUCCESS if report else ChatMessage.Status.FAILED,
            tool_calls_count=run.tool_calls,
            model_name=_model_of(run),
            total_cost_usd=run.cost_usd,
        )
        if question:
            question.response_message = message
            question.save(update_fields=["response_message"])
        session.message_count = ChatMessage.objects.filter(session_id=run.session_id).count()
        session.turn_count += 1
        session.total_cost_usd = (session.total_cost_usd or Decimal(0)) + Decimal(run.cost_usd)
        if report:
            session.conversation_summary = self._remember(session, run, report)
            session.summary_updated_at = timezone.now()
        session.save()
        return message.message_id

    @staticmethod
    def _remember(session: ChatSession, run: ResearchRun, report: Report) -> str:
        """Put the report into the rolling summary, so that a follow-up question knows it.

        Built by code from the checked report: no model call.
        """
        summary = ConversationSummary.objects.filter(session=session).first()
        summary = summary or ConversationSummary(session=session)
        said = [item.text for item in report.short_answer]
        said += [finding.heading for finding in report.findings]
        entry = f"A research report was given on: {run.question[:300]}\nIn short: {'; '.join(said)}"
        summary.text = "\n".join(filter(None, [summary.text[:500], entry[:_SUMMARY_CHARS]]))
        refs = [source.ref for source in report.sources] + summary.texts_referenced
        summary.texts_referenced = list(dict.fromkeys(refs))[:20]
        summary.turn_count += 1
        summary.last_updated = timezone.now()
        summary.save()
        return summary.to_prompt_text()
