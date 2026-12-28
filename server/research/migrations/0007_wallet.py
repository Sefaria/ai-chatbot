import uuid

import django.db.models.deletion
from django.db import migrations, models

# Columns that cannot be null, and the value the database gives one left out
_DEFAULTS = (
    ("research_researchrun", "provider"),
    ("research_researchrun", "account"),
    ("research_researchrun", "page_client"),
    ("research_researchworker", "kind"),
)


def keep_older_code_working(apps, schema_editor):
    """As in 0006: every preview runs on one database. Older code leaves the new columns out
    of its inserts, and deletes runs without knowing that turns hang on them."""
    if schema_editor.connection.vendor != "postgresql":
        return
    for table, column in _DEFAULTS:
        schema_editor.execute(f"ALTER TABLE {table} ALTER COLUMN {column} SET DEFAULT ''")
    schema_editor.execute(
        "ALTER TABLE research_researchrelayturn ADD CONSTRAINT research_relay_turn_run_fk "
        "FOREIGN KEY (run_id) REFERENCES research_researchrun (id) ON DELETE CASCADE"
    )


def _text(max_length):
    return models.CharField(blank=True, default="", max_length=max_length)


class Migration(migrations.Migration):
    dependencies = [("research", "0006_trace")]

    operations = [
        migrations.AddField(model_name="researchrun", name="provider", field=_text(10)),
        migrations.AddField(model_name="researchrun", name="account", field=_text(60)),
        migrations.AddField(model_name="researchrun", name="page_client", field=_text(64)),
        migrations.AddField(
            model_name="researchrun",
            name="page_seen_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(model_name="researchworker", name="kind", field=_text(10)),
        migrations.CreateModel(
            name="ResearchRelayTurn",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("seq", models.PositiveIntegerField()),
                ("conversation", models.CharField(max_length=36)),
                ("messages_added", models.JSONField(default=list)),
                ("tools", models.JSONField(default=list)),
                ("options", models.JSONField(default=dict)),
                (
                    "state",
                    models.CharField(
                        choices=[
                            ("open", "Open"),
                            ("claimed", "Claimed"),
                            ("answered", "Answered"),
                            ("cancelled", "Cancelled"),
                        ],
                        default="open",
                        max_length=10,
                    ),
                ),
                ("claimed_by", models.CharField(blank=True, default="", max_length=64)),
                ("response", models.JSONField(blank=True, null=True)),
                ("error", models.JSONField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "run",
                    models.ForeignKey(
                        db_constraint=False,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="relay_turns",
                        to="research.researchrun",
                    ),
                ),
            ],
            options={"ordering": ["seq"]},
        ),
        migrations.AddConstraint(
            model_name="researchrelayturn",
            constraint=models.UniqueConstraint(
                fields=("run", "seq"), name="research_relay_turn_run_seq"
            ),
        ),
        migrations.RunPython(keep_older_code_working, migrations.RunPython.noop),
    ]
