"""The nightly update: run the Profile job for every user with a screened prompt since their last
run, or whose Instructions changed or were toggled since then. Safe to run twice: a run moves
`last_run_at`, so the second finds nobody due.

Fair under a daily pool: users with a Profile run before come first (oldest run first), then new
users active in the last PERSONALIZATION_NIGHTLY_ACTIVE_DAYS days. Users are screened one at a
time, just before their run. The loop stops when the nightly pool is empty or the time budget
(PERSONALIZATION_NIGHTLY_MAX_MINUTES) is used up; the rest are reported as unserved."""

from __future__ import annotations

import logging
import time

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from chat.V2.personalization import gate, profile_job, profile_store, quota, tracing

logger = logging.getLogger(__name__)

# unserved = due users not run, plus candidates not reached (they may not be due)
RAN = ("applied", "no_change", "rejected", "failed")  # the job got as far as a run outcome
FAILED = ("failed", "exception")


def is_due(user_id: str) -> bool:
    if not gate.enabled_for(user_id):
        return False
    settings_ = profile_store.get_settings(user_id)
    last_run = settings_.last_run_at
    instructions_moved = settings_.instructions_updated_at is not None and (
        last_run is None or settings_.instructions_updated_at > last_run
    )
    return bool(instructions_moved or profile_store.unprocessed_user_prompts(user_id, last_run))


class Command(BaseCommand):
    help = (
        "Run the nightly Profile update for users with new prompts or changed Instructions. "
        "Never-run users are served only if active in the last PERSONALIZATION_NIGHTLY_ACTIVE_DAYS "
        "days (default 30), so the first night is not the whole history."
    )

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="list the users, run nothing")

    def handle(self, *args, **options):
        if not gate.nightly_enabled():
            logger.info(
                "personalization nightly skipped: PERSONALIZATION_NIGHTLY_ENABLED is not true"
            )
            self.stdout.write("dream skipped: the nightly run is switched off")
            return
        now = timezone.now()
        active_days = quota.limit("PERSONALIZATION_NIGHTLY_ACTIVE_DAYS", 30)
        budget = quota.limit("PERSONALIZATION_NIGHTLY_MAX_MINUTES", 240) * 60
        candidates = profile_store.nightly_candidates(now, active_days)
        if options["dry_run"]:
            due = [u for u in candidates if is_due(u)]
            self.stdout.write(
                f"dream dry run: {len(due)} user(s) due of {len(candidates)} candidate(s)"
            )
            return

        logger.info("personalization nightly start: candidates=%d", len(candidates))
        # One Braintrust trace per night: a span per user run under a batch span.
        batch = None
        bt_logger = tracing.get_logger()
        if bt_logger is not None:
            try:
                batch = bt_logger.start_span(
                    name="personalization-nightly", metadata={"candidates": len(candidates)}
                )
            except Exception:
                batch = None
        started = time.monotonic()
        counts: dict[str, int] = {}
        due = served = examined = 0
        cost = 0.0
        stop = "none"
        for user_id in candidates:
            if time.monotonic() - started >= budget:
                stop = "time"
                break
            if quota.nightly_pool_left(now) <= 0:  # checked first: a full pool costs no model call
                stop = "pool"
                break
            examined += 1
            try:
                if not is_due(user_id):
                    continue
                due += 1
                span = tracing.start_job_span(batch, user_id, "nightly")
                result = None
                try:
                    result = profile_job.run_profile_job(user_id, "nightly", now=now)
                finally:
                    tracing.end_job_span(span, result)
                status = result.status
                cost += result.cost_usd or 0.0
            except Exception as exc:  # one user's error must not end the night
                status = "exception"
                self.stderr.write(f"dream: user failed: {type(exc).__name__}")
            counts[status] = counts.get(status, 0) + 1
            if status in RAN:
                served += 1
            if status == "quota":  # the pool ran out between the check and the take
                stop = "pool"
                break
        attempted = sum(counts.values())
        not_screened = len(candidates) - examined
        summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "none"
        unserved = due - served + not_screened
        self.stdout.write(
            f"dream: {attempted} user(s) run ({summary}); candidates={len(candidates)} "
            f"due={due} unserved={unserved} not_screened={not_screened} stopped={stop}"
        )
        totals = {
            "served": served,
            "applied": counts.get("applied", 0),
            "no_change": counts.get("no_change", 0),
            "rejected": counts.get("rejected", 0),
            "failed": counts.get("failed", 0) + counts.get("exception", 0),
            "over_limit": counts.get("quota", 0),
            "busy": counts.get("busy", 0),
            "candidates": len(candidates),
            "due": due,
            "unserved": unserved,
            "cost_usd": round(cost, 6),
        }
        logger.info(
            "personalization nightly end: stopped=%s %s",
            stop,
            " ".join(f"{k}={v}" for k, v in totals.items()),
        )
        if batch is not None:
            try:
                batch.log(metadata={"stopped": stop, "summary": totals}, metrics=totals)
                batch.end()
            except Exception:
                logger.debug("Could not close the nightly span", exc_info=True)
            tracing.flush()
        if attempted and all(status in FAILED for status in counts):
            raise CommandError("dream: every attempted user failed")
