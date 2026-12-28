"""manage.py run_research_worker: the process that does deep research, one run at a time.

With --wallet it takes only the runs that the person's own AI account answers.
"""

import logging
import signal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from ... import lead
from ...loop import make_loop
from ...worker import Worker

logger = logging.getLogger("chat.research")

EFFORTS = ("low", "medium", "high", "xhigh", "max")


class Command(BaseCommand):
    help = "Run the deep research worker."

    def add_arguments(self, parser):
        parser.add_argument(
            "--wallet",
            action="store_true",
            help="Take only the runs on the person's own AI account.",
        )

    def handle(self, *args, **options):
        wallet, loop = options["wallet"], None
        if not wallet:  # a wallet worker asks no model of ours, so it needs no setup for one
            loop = make_loop()
            if problem := lead.problem():
                raise CommandError(problem)
            if settings.DEEP_RESEARCH_EFFORT not in EFFORTS:
                raise CommandError(f"DEEP_RESEARCH_EFFORT must be one of {', '.join(EFFORTS)}")
        # Request logs of the HTTP client hold queries and refs.
        logging.getLogger("httpx").setLevel(logging.WARNING)

        worker = Worker(loop, wallet=wallet)  # refuses an unknown DEEP_RESEARCH_BACKEND
        logger.info("research backend=%s wallet=%s", settings.DEEP_RESEARCH_BACKEND, wallet)
        signal.signal(signal.SIGTERM, worker.shutdown)
        signal.signal(signal.SIGINT, worker.shutdown)
        worker.run_forever()
