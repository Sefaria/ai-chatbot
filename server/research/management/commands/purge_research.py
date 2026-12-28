"""manage.py purge_research: delete old runs, with their events, passages, trace rows and turns.

The question and the report are chat messages, and stay.
"""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from ... import record
from ...models import ResearchRelayTurn, ResearchRun


class Command(BaseCommand):
    help = "Delete research runs older than RESEARCH_RETENTION_DAYS days."

    def handle(self, *args, **options):
        before = timezone.now() - timedelta(days=settings.RESEARCH_RETENTION_DAYS)
        old = ResearchRun.objects.filter(created_at__lt=before)
        ResearchRelayTurn.objects.filter(run__in=old).delete()  # of a run kept below too
        if record.on():
            # Emptied already; kept until what was sent of it is taken back (record.sweep)
            old = old.exclude(trace=record.DELETE)
        _, deleted = old.delete()
        self.stdout.write(f"Deleted {deleted.get('research.ResearchRun', 0)} research runs.")
