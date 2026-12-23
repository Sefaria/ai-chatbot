import django.db.models.deletion
from django.db import migrations, models

# Columns that cannot be null, and the value the database gives one left out
_DEFAULTS = (
    ("research_researchrun", "trace_seq", "0"),
    ("research_researchtrace", "attempt", "0"),
    ("research_researchtrace", "stage", "''"),
    ("research_researchtrace", "kind", "''"),
    ("research_researchtrace", "name", "''"),
    ("research_researchtrace", "data", "'{}'::jsonb"),
    ("research_researchtrace", "tokens", "'{}'::jsonb"),
)


def keep_older_code_working(apps, schema_editor):
    """Every preview runs on one database. Code from before this migration leaves trace_seq
    out of its inserts (as in 0002 and 0005), and deletes runs without knowing that rows
    hang on them: the database removes those itself."""
    if schema_editor.connection.vendor != "postgresql":
        return
    for table, column, default in _DEFAULTS:
        schema_editor.execute(f"ALTER TABLE {table} ALTER COLUMN {column} SET DEFAULT {default}")
    schema_editor.execute(
        "ALTER TABLE research_researchtrace ADD CONSTRAINT research_trace_run_fk "
        "FOREIGN KEY (run_id) REFERENCES research_researchrun (id) ON DELETE CASCADE"
    )


class Migration(migrations.Migration):
    dependencies = [("research", "0005_plan_report")]

    operations = [
        migrations.AddField(
            model_name="researchrun",
            name="trace_seq",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.CreateModel(
            name="ResearchTrace",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("seq", models.PositiveIntegerField()),
                ("attempt", models.PositiveSmallIntegerField()),
                ("stage", models.CharField(max_length=10)),
                ("kind", models.CharField(max_length=12)),
                ("name", models.CharField(max_length=100)),
                ("started_at", models.DateTimeField()),
                ("ended_at", models.DateTimeField()),
                ("data", models.JSONField(default=dict)),
                ("tokens", models.JSONField(blank=True, default=dict)),
                (
                    "cost_usd",
                    models.DecimalField(blank=True, decimal_places=6, max_digits=10, null=True),
                ),
                (
                    "run",
                    models.ForeignKey(
                        db_constraint=False,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="trace_rows",
                        to="research.researchrun",
                    ),
                ),
            ],
            options={"ordering": ["seq"]},
        ),
        migrations.AddConstraint(
            model_name="researchtrace",
            constraint=models.UniqueConstraint(
                fields=("run", "seq"), name="research_trace_run_seq"
            ),
        ),
        migrations.RunPython(keep_older_code_working, migrations.RunPython.noop),
    ]
