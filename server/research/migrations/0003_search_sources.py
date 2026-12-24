from django.db import migrations, models


def keep_database_default(apps, schema_editor):
    """As in 0002: code from before this column leaves it out of its inserts."""
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(
            "ALTER TABLE research_researchrun ALTER COLUMN search_sources SET DEFAULT '[]'::jsonb"
        )


class Migration(migrations.Migration):
    dependencies = [("research", "0002_run_title_source_category")]

    operations = [
        migrations.CreateModel(
            name="ResearchPreference",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("user_id", models.CharField(max_length=100, unique=True)),
                ("sources", models.JSONField(default=list)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
        ),
        migrations.AddField(
            model_name="researchrun",
            name="search_sources",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.RunPython(keep_database_default, migrations.RunPython.noop),
    ]
