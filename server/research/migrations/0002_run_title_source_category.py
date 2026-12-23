from django.db import migrations, models

_COLUMNS = (("research_researchrun", "title"), ("research_researchsource", "category"))


def keep_database_defaults(apps, schema_editor):
    """Django drops a column's default once the rows are filled. Code from before these
    columns, running beside this one, leaves them out of its inserts, so Postgres keeps one.
    """
    if schema_editor.connection.vendor == "postgresql":
        for table, column in _COLUMNS:
            schema_editor.execute(f"ALTER TABLE {table} ALTER COLUMN {column} SET DEFAULT ''")


class Migration(migrations.Migration):
    dependencies = [("research", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="researchrun",
            name="title",
            field=models.CharField(blank=True, default="", max_length=100),
        ),
        migrations.AddField(
            model_name="researchsource",
            name="category",
            field=models.CharField(blank=True, default="", max_length=50),
        ),
        migrations.RunPython(keep_database_defaults, migrations.RunPython.noop),
    ]
