"""manage.py export_research_runs: every run still kept, as one JSON object a line, with the
rows of its process under "trace" (--no-trace leaves them out: they are the bulk of it).

The output holds what people asked and what they were answered: keep it as such.
"""

import json
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from ...models import ResearchRun
from ...record import record

TRACE = "seq attempt stage kind name started_at ended_at data tokens cost_usd".split()


class Command(BaseCommand):
    help = "Write research runs as JSON lines, oldest first."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, help="Only runs created in the last so many days.")
        parser.add_argument("--no-trace", action="store_true", help="Leave the process out.")

    def handle(self, *args, days=None, no_trace=False, **options):
        # An empty question: deleted with its conversation.
        runs = ResearchRun.objects.exclude(question="").order_by("created_at")
        if days:
            runs = runs.filter(created_at__gte=timezone.now() - timedelta(days=days))
        for run in runs.iterator(chunk_size=100):
            line = record(run)
            if not no_trace:
                line["trace"] = list(run.trace_rows.order_by("seq").values(*TRACE))
            self.stdout.write(json.dumps(line, ensure_ascii=False, default=str))
