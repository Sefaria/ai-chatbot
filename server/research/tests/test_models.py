import pytest
from django.db import IntegrityError, transaction

from research.models import ResearchEvent, ResearchSource
from research.tests.helpers import make_run

pytestmark = pytest.mark.django_db


def test_one_unfinished_run_per_session():
    make_run(session_id="s", status="done")
    make_run(session_id="s", status="plan_ready")

    with pytest.raises(IntegrityError), transaction.atomic():
        make_run(session_id="s", status="planning")


def test_event_seq_is_unique_per_run():
    run = make_run()
    ResearchEvent.objects.create(run=run, seq=1, type="check")

    with pytest.raises(IntegrityError), transaction.atomic():
        ResearchEvent.objects.create(run=run, seq=1, type="write")


def test_source_is_unique_per_run_ref_and_version():
    run = make_run()
    values = {"run": run, "ref": "Berakhot 2a", "language": "he", "text": "x"}
    ResearchSource.objects.create(version_title="A", **values)
    ResearchSource.objects.create(version_title="B", **values)

    with pytest.raises(IntegrityError), transaction.atomic():
        ResearchSource.objects.create(version_title="A", **values)
