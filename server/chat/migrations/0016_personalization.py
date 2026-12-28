"""Personalization: settings, Profile sections, writer runs, job quotas and locks.

Squashed from 0016_profile_memory .. 0027_testing_switches_default_off and optimized by hand to
the final schema. `replaces` lets a database that applied those twelve (the shared preview DB)
mark this one applied without running it; a fresh database runs it directly. Once no database
is left between 0016 and 0027, `replaces` can go.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    replaces = [
        ("chat", "0016_profile_memory"),
        ("chat", "0017_profile_generation"),
        ("chat", "0018_profile_revision"),
        ("chat", "0019_observation_quarantine"),
        ("chat", "0020_lab_schema"),
        ("chat", "0021_lab_quota"),
        ("chat", "0022_profile_poc"),
        ("chat", "0023_notice_message_id"),
        ("chat", "0024_chatmessage_personalization"),
        ("chat", "0025_testing_switches_default_on"),
        ("chat", "0026_p13n_update_fields"),
        ("chat", "0027_testing_switches_default_off"),
    ]

    dependencies = [
        ("chat", "0015_chatmessage_message_kind"),
    ]

    operations = [
        migrations.CreateModel(
            name="LabJobLock",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("user_id", models.CharField(max_length=100, unique=True)),
                ("running", models.BooleanField(default=False)),
                ("started_at", models.DateTimeField(null=True)),
            ],
        ),
        migrations.CreateModel(
            name="LabQuota",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("scope", models.CharField(max_length=16)),
                ("key", models.CharField(max_length=100)),
                ("window_start", models.DateTimeField()),
                ("count", models.PositiveIntegerField(default=0)),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("scope", "key", "window_start"), name="lab_quota_scope_key_window"
                    )
                ],
            },
        ),
        migrations.CreateModel(
            name="PersonalizationSettings",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("user_id", models.CharField(max_length=100, unique=True)),
                ("instructions_text", models.CharField(blank=True, default="", max_length=300)),
                ("instructions_enabled", models.BooleanField(default=True)),
                ("instructions_updated_at", models.DateTimeField(blank=True, null=True)),
                ("profile_enabled", models.BooleanField(default=True)),
                ("profile_updated_at", models.DateTimeField(blank=True, null=True)),
                ("profile_updated_by", models.CharField(blank=True, max_length=10, null=True)),
                ("profile_revision", models.PositiveIntegerField(default=0)),
                ("processed_through", models.DateTimeField(blank=True, null=True)),
                ("cleared_at", models.DateTimeField(blank=True, null=True)),
                ("last_run_at", models.DateTimeField(blank=True, null=True)),
                ("notice_pending", models.BooleanField(default=False)),
                ("notice_message_id", models.CharField(blank=True, default="", max_length=100)),
                ("show_plain_response", models.BooleanField(default=False)),
                ("update_every_message", models.BooleanField(default=False)),
            ],
        ),
        migrations.CreateModel(
            name="ProfileSection",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("user_id", models.CharField(db_index=True, max_length=100)),
                (
                    "kind",
                    models.CharField(
                        choices=[("core", "Core"), ("dynamic", "Dynamic")], max_length=10
                    ),
                ),
                ("key", models.CharField(blank=True, max_length=40, null=True)),
                ("heading", models.CharField(max_length=100)),
                ("body", models.TextField()),
                (
                    "origin",
                    models.CharField(
                        choices=[("stated", "Stated"), ("inferred", "Inferred"), ("user", "User")],
                        default="inferred",
                        max_length=10,
                    ),
                ),
                ("last_supported_at", models.DateTimeField()),
                ("position", models.PositiveSmallIntegerField(default=0)),
            ],
            options={
                "ordering": ["position"],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("user_id", "heading"), name="uniq_profile_section_heading"
                    )
                ],
            },
        ),
        migrations.AddField(
            model_name="chatmessage",
            name="personalization",
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.CreateModel(
            name="ProfileWriterRun",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("user_id", models.CharField(db_index=True, max_length=100)),
                ("trigger", models.CharField(max_length=20)),
                ("window", models.CharField(default="session", max_length=10)),
                ("started_at", models.DateTimeField()),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
                ("watermark_from", models.DateTimeField(blank=True, null=True)),
                ("watermark_to", models.DateTimeField(blank=True, null=True)),
                ("prompt_ids", models.JSONField(default=list)),
                ("extraction", models.TextField(blank=True, default="")),
                ("profile_before", models.TextField(blank=True, default="")),
                ("profile_after", models.TextField(blank=True, default="")),
                ("chapter_hashes", models.JSONField(default=dict)),
                ("model", models.CharField(blank=True, default="", max_length=100)),
                ("input_tokens", models.IntegerField(blank=True, null=True)),
                ("output_tokens", models.IntegerField(blank=True, null=True)),
                (
                    "cost_usd",
                    models.DecimalField(blank=True, decimal_places=6, max_digits=10, null=True),
                ),
                ("status", models.CharField(max_length=12)),
                ("failed_check", models.CharField(blank=True, default="", max_length=40)),
                ("reason", models.CharField(blank=True, default="", max_length=200)),
            ],
            options={
                "indexes": [
                    models.Index(
                        fields=["user_id", "started_at"], name="chat_profil_user_id_d6cb01_idx"
                    )
                ],
            },
        ),
    ]
