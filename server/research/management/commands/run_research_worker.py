"""manage.py run_research_worker: the process that does deep research, one run at a time."""

import logging
import signal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from chat.V2.pricing import compute_cost

from ...loop import make_loop
from ...worker import Worker

logger = logging.getLogger("chat.research")

EFFORTS = ("low", "medium", "high", "xhigh", "max")


class Command(BaseCommand):
    help = "Run the deep research worker."

    def handle(self, *args, **options):
        loop = make_loop()
        if compute_cost(settings.DEEP_RESEARCH_MODEL, 0, 0) is None:
            raise CommandError("DEEP_RESEARCH_MODEL has no price in model_pricing.json")
        if settings.DEEP_RESEARCH_EFFORT not in EFFORTS:
            raise CommandError(f"DEEP_RESEARCH_EFFORT must be one of {', '.join(EFFORTS)}")
        # Request logs of the HTTP client hold queries and refs.
        logging.getLogger("httpx").setLevel(logging.WARNING)

        worker = Worker(loop)  # refuses an unknown DEEP_RESEARCH_BACKEND
        logger.info("research backend=%s", settings.DEEP_RESEARCH_BACKEND)
        signal.signal(signal.SIGTERM, worker.shutdown)
        signal.signal(signal.SIGINT, worker.shutdown)
        worker.run_forever()
