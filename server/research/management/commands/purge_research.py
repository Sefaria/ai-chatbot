"""manage.py purge_research: delete old runs, with their events and passages.

The question and the report are chat messages, and stay.
"""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from ...models import ResearchRun


class Command(BaseCommand):
    help = "Delete research runs older than RESEARCH_RETENTION_DAYS days."

    def handle(self, *args, **options):
        before = timezone.now() - timedelta(days=settings.RESEARCH_RETENTION_DAYS)
        _, deleted = ResearchRun.objects.filter(created_at__lt=before).delete()
        self.stdout.write(f"Deleted {deleted.get('research.ResearchRun', 0)} research runs.")
