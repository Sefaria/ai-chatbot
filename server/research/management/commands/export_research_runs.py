"""manage.py export_research_runs: every run still kept, as one JSON object a line.

The output holds what people asked and what they were answered: keep it as such.
"""

import json
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from ...models import ResearchRun
from ...record import record


class Command(BaseCommand):
    help = "Write research runs as JSON lines, oldest first."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, help="Only runs created in the last so many days.")

    def handle(self, *args, days=None, **options):
        # An empty question: deleted with its conversation.
        runs = ResearchRun.objects.exclude(question="").order_by("created_at")
        if days:
            runs = runs.filter(created_at__gte=timezone.now() - timedelta(days=days))
        for run in runs.iterator(chunk_size=100):
            self.stdout.write(json.dumps(record(run), ensure_ascii=False, default=str))
