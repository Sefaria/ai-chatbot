from django.db import migrations, models


def keep_database_default(apps, schema_editor):
    """As in 0002: code from before this column leaves it out of its inserts, and every
    preview runs on one database."""
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(
            "ALTER TABLE research_researchrun ALTER COLUMN plan_report SET DEFAULT ''"
        )


class Migration(migrations.Migration):
    dependencies = [("research", "0003_search_sources")]

    operations = [
        migrations.AddField(
            model_name="researchrun",
            name="plan_report",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.RunPython(keep_database_default, migrations.RunPython.noop),
    ]
