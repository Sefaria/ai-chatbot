from django.db import migrations, models

_DEFAULTS = (
    ("research_researchworker", "meaning_check", "''"),
    ("research_researchrun", "model", "''"),
    ("research_researchrun", "model_fallback_from", "''"),
    ("research_researchpreference", "model", "''"),
    ("research_researchrun", "plan_proposed", "'[]'::jsonb"),
    ("research_researchrun", "usage", "'{}'::jsonb"),
    ("research_researchrun", "checks", "'[]'::jsonb"),
    ("research_researchrun", "app_version", "''"),
    ("research_researchrun", "trace", "''"),
)


def keep_database_defaults(apps, schema_editor):
    """As in 0002: code from before these columns, running beside this one on the same
    database, leaves them out of its inserts, so Postgres keeps a default for each.
    """
    if schema_editor.connection.vendor == "postgresql":
        for table, column, default in _DEFAULTS:
            schema_editor.execute(
                f"ALTER TABLE {table} ALTER COLUMN {column} SET DEFAULT {default}"
            )


class Migration(migrations.Migration):
    dependencies = [("research", "0003_search_sources")]

    operations = [
        migrations.AddField(
            model_name="researchworker",
            name="meaning_check",
            field=models.CharField(blank=True, default="", max_length=20),
        ),
        migrations.AddField(
            model_name="researchworker",
            name="meaning_checked_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="researchrun",
            name="model",
            field=models.CharField(blank=True, default="", max_length=60),
        ),
        migrations.AddField(
            model_name="researchrun",
            name="model_fallback_from",
            field=models.CharField(blank=True, default="", max_length=60),
        ),
        migrations.AddField(
            model_name="researchpreference",
            name="model",
            field=models.CharField(blank=True, default="", max_length=60),
        ),
        migrations.AddField(
            model_name="researchrun",
            name="plan_proposed",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="researchrun",
            name="usage",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="researchrun",
            name="checks",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="researchrun",
            name="app_version",
            field=models.CharField(blank=True, default="", max_length=60),
        ),
        migrations.AddField(
            model_name="researchrun",
            name="trace",
            field=models.CharField(blank=True, default="", max_length=10),
        ),
        migrations.RunPython(keep_database_defaults, migrations.RunPython.noop),
    ]
