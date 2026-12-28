"""
Deep research: a run, what happened in it, what it read, and which workers are alive.

The question and the report are ordinary ChatMessage rows, so history works. Run.status is
changed only through states.py.
"""

import uuid

from django.db import models
from django.utils import timezone


class ResearchRun(models.Model):
    class Status(models.TextChoices):
        PLANNING = "planning"
        NEEDS_ANSWER = "needs_answer"
        PLAN_READY = "plan_ready"
        QUEUED = "queued"
        RUNNING = "running"
        STOPPING = "stopping"
        DONE = "done"
        PARTIAL = "partial"
        STOPPED = "stopped"
        FAILED = "failed"
        CANCELLED = "cancelled"
        EXPIRED = "expired"

    UNFINISHED = (
        Status.PLANNING,
        Status.NEEDS_ANSWER,
        Status.PLAN_READY,
        Status.QUEUED,
        Status.RUNNING,
        Status.STOPPING,
    )

    # `provider` of a run whose model turns the person's own AI account answers, and `kind` of
    # the worker that takes such runs
    WALLET = "wallet"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # Owner, as chat stores it: never the raw Sefaria user id.
    user_id = models.CharField(max_length=100)
    session_id = models.CharField(max_length=100)
    message_id = models.CharField(max_length=100)  # as the widget sent it
    # The saved question's ChatMessage; its own id when the widget's was already taken
    question_message_id = models.CharField(max_length=100, blank=True, default="")

    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PLANNING)
    question = models.TextField()
    clarification = models.TextField(blank=True, default="")
    answer = models.TextField(blank=True, default="")
    plan = models.JSONField(default=list)
    # What the report will contain, as the plan says it: one phrase a line
    plan_report = models.TextField(blank=True, default="")
    # The plan as the planner gave it: `plan` is what was started, which the person may edit
    plan_proposed = models.JSONField(default=list, blank=True)
    # A short name for the research, from the planner; "" when it gave none
    title = models.CharField(max_length=100, blank=True, default="")
    # The lead model (lead.py): the choice at creation, then at start; "" on an older run
    model = models.CharField(max_length=60, blank=True, default="")
    model_fallback_from = models.CharField(max_length=60, blank=True, default="")
    # What it searches with (sources.py), as the person had chosen when it was started;
    # empty until then, and on an older run, which means all. ("sources" is the passages it read.)
    search_sources = models.JSONField(default=list, blank=True)
    language = models.CharField(max_length=2)
    locale = models.CharField(max_length=10, blank=True, default="")
    # The Sefaria the person asked from; the worker has no request to read it from.
    sefaria_base_url = models.CharField(max_length=200, blank=True, default="")

    # Limits, copied from settings at creation
    limit_seconds = models.PositiveIntegerField()
    limit_tool_calls = models.PositiveIntegerField()
    limit_cost_usd = models.DecimalField(max_digits=10, decimal_places=6)

    # Counters
    tool_calls = models.PositiveIntegerField(default=0)
    sources_read = models.PositiveIntegerField(default=0)
    cost_usd = models.DecimalField(max_digits=10, decimal_places=6, default=0)
    usage = models.JSONField(default=dict, blank=True)  # tokens, by kind

    # For analysis (record.py): what each check of the report changed, the server's commit,
    # and whether the run is to be sent
    checks = models.JSONField(default=list, blank=True)
    app_version = models.CharField(max_length=60, blank=True, default="")
    trace = models.CharField(max_length=10, blank=True, default="")
    # The highest seq of a trace row ever written: how many child spans there may be to
    # take back, also once the rows are gone
    trace_seq = models.PositiveIntegerField(default=0)

    # Who answers the model turns of the research: "" is Sefaria's key, WALLET the person's
    # account, named `account` by their wallet when they started it
    provider = models.CharField(max_length=10, blank=True, default="")
    account = models.CharField(max_length=60, blank=True, default="")
    # The browser tab that answers the turns (its clientId), and when it was last heard from
    page_client = models.CharField(max_length=64, blank=True, default="")
    page_seen_at = models.DateTimeField(null=True, blank=True)

    # Worker lease
    lease_owner = models.CharField(max_length=100, blank=True, default="")
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    attempt = models.PositiveSmallIntegerField(default=0)

    stop_requested = models.BooleanField(default=False)
    stop_reason = models.CharField(max_length=30, blank=True, default="")
    # Short findings the model saved on the way: what a partial report is built from.
    notes = models.JSONField(default=list, blank=True)
    report = models.JSONField(null=True, blank=True)
    report_message_id = models.CharField(max_length=100, blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["status", "created_at"], name="research_run_queue"),
            models.Index(fields=["user_id", "created_at"], name="research_run_owner"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["session_id"],
                condition=models.Q(
                    status__in=[
                        "planning",
                        "needs_answer",
                        "plan_ready",
                        "queued",
                        "running",
                        "stopping",
                    ]
                ),
                name="research_one_unfinished_run_per_session",
            )
        ]


class ResearchEvent(models.Model):
    """One step the person can see. The widget words it from type and args."""

    run = models.ForeignKey(ResearchRun, on_delete=models.CASCADE, related_name="events")
    seq = models.PositiveIntegerField()
    type = models.CharField(max_length=20)
    args = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["seq"]
        constraints = [
            models.UniqueConstraint(fields=["run", "seq"], name="research_event_run_seq")
        ]


class ResearchSource(models.Model):
    """The full text of a passage opened in a run: what quotes are checked against."""

    run = models.ForeignKey(ResearchRun, on_delete=models.CASCADE, related_name="sources")
    ref = models.CharField(max_length=500)
    he_ref = models.CharField(max_length=500, blank=True, default="")
    version_title = models.CharField(max_length=500)
    # The book's primary category on Sefaria ("Talmud"); "" when it is not known
    category = models.CharField(max_length=50, blank=True, default="")
    language = models.CharField(max_length=20)
    text = models.TextField()
    # [[segment ref, text], ...], so that a cited segment can be checked on its own.
    segments = models.JSONField(default=list)
    opened_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["run", "ref", "version_title", "language"], name="research_source_version"
            )
        ]


class ResearchTrace(models.Model):
    """One part of a recorded run's process (trace.py)."""

    # No constraint of Django's: the database's own cascades (migration 0006), so that older
    # code, which shares the database and knows nothing of this table, can delete a run.
    run = models.ForeignKey(
        ResearchRun, on_delete=models.CASCADE, related_name="trace_rows", db_constraint=False
    )
    seq = models.PositiveIntegerField()
    attempt = models.PositiveSmallIntegerField()
    stage = models.CharField(max_length=10)  # "plan" or "research"
    kind = models.CharField(max_length=12)  # "turn", "tool", "compaction" or "loop"
    name = models.CharField(max_length=100)  # the tool, or the model
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField()
    data = models.JSONField(default=dict)
    tokens = models.JSONField(default=dict, blank=True)
    cost_usd = models.DecimalField(max_digits=10, decimal_places=6, null=True, blank=True)

    class Meta:
        ordering = ["seq"]
        constraints = [
            models.UniqueConstraint(fields=["run", "seq"], name="research_trace_run_seq")
        ]


class ResearchRelayTurn(models.Model):
    """One model turn of a wallet run, waiting for the person's page to answer it.

    Holds the conversation as it is sent to the person's account. Written through
    states.add_turn and deleted when the run ends.
    """

    class State(models.TextChoices):
        OPEN = "open"
        CLAIMED = "claimed"
        ANSWERED = "answered"
        CANCELLED = "cancelled"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # The database's own cascade, as ResearchTrace has (migration 0007)
    run = models.ForeignKey(
        ResearchRun, on_delete=models.CASCADE, related_name="relay_turns", db_constraint=False
    )
    seq = models.PositiveIntegerField()
    # One start of the model loop: its turns' messages_added, in order, are the conversation
    conversation = models.CharField(max_length=36)
    messages_added = models.JSONField(default=list)
    tools = models.JSONField(default=list)
    options = models.JSONField(default=dict)
    state = models.CharField(max_length=10, choices=State.choices, default=State.OPEN)
    claimed_by = models.CharField(max_length=64, blank=True, default="")
    response = models.JSONField(null=True, blank=True)
    error = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["seq"]
        constraints = [
            models.UniqueConstraint(fields=["run", "seq"], name="research_relay_turn_run_seq")
        ]


class ResearchPreference(models.Model):
    """What a person's next research runs search with."""

    user_id = models.CharField(max_length=100, unique=True)  # as on ResearchRun
    sources = models.JSONField(default=list)
    model = models.CharField(max_length=60, blank=True, default="")  # "": none chosen
    updated_at = models.DateTimeField(auto_now=True)


class ResearchWorker(models.Model):
    """Heartbeat of a worker process."""

    worker_id = models.CharField(max_length=100, unique=True)
    seen_at = models.DateTimeField()
    # "" takes normal runs, ResearchRun.WALLET only wallet runs
    kind = models.CharField(max_length=10, blank=True, default="")
    # What this worker's last check of search by meaning came to (search.why_silent, or "ok")
    meaning_check = models.CharField(max_length=20, blank=True, default="")
    meaning_checked_at = models.DateTimeField(null=True, blank=True)
