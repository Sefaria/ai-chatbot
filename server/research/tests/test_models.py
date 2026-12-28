import pytest
from django.db import IntegrityError, connection, transaction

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


@pytest.mark.django_db
def test_code_from_before_a_column_was_added_can_still_insert():
    """Such code leaves the column out of its insert, so the database must hold a default."""
    if connection.vendor != "postgresql":
        pytest.skip("Postgres only")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT table_name, column_default FROM information_schema.columns WHERE "
            "(table_name, column_name) IN (('research_researchrun', 'title'), "
            "('research_researchsource', 'category'), "
            "('research_researchrun', 'search_sources')) ORDER BY table_name, column_name"
        )
        defaults = cursor.fetchall()

    assert [(table, default.split("::")[0]) for table, default in defaults] == [
        ("research_researchrun", "'[]'"),
        ("research_researchrun", "''"),
        ("research_researchsource", "''"),
    ]
