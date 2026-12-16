# Generated migration for Plan 01 — AlertTransition Model
# FR-AU-001, FR-AU-003, DR-010, DR-011

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("analytics", "0029_alert_lifecycle"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="AlertTransition",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "action",
                    models.CharField(
                        max_length=16,
                        choices=[
                            ("create", "Dibuat"),
                            ("acknowledge", "Diakui"),
                            ("assign", "Ditugaskan"),
                            ("reassign", "Ditugaskan Ulang"),
                            ("resolve", "Diselesaikan"),
                            ("reopen", "Dibuka Kembali"),
                            ("convert", "Dikonversi ke Incident"),
                        ],
                    ),
                ),
                ("from_status", models.CharField(max_length=20, null=True, blank=True)),
                ("to_status", models.CharField(max_length=20)),
                ("note", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                (
                    "alert",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="transitions",
                        to="analytics.alert",
                    ),
                ),
                (
                    "actor",
                    models.ForeignKey(
                        null=True,
                        blank=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="alert_transitions",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "assignee_from",
                    models.ForeignKey(
                        null=True,
                        blank=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "assignee_to",
                    models.ForeignKey(
                        null=True,
                        blank=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "analytics_alert_transition",
                "ordering": ["created_at", "id"],
            },
        ),
        migrations.AddIndex(
            model_name="alerttransition",
            index=models.Index(
                fields=["alert", "created_at", "id"], name="analytics_a_alert_i_d6e1fc_idx"
            ),
        ),
    ]
