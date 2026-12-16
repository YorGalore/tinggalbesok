# Generated migration for Plan 01 — Alert Lifecycle
# FR-LC-001..008, DR-001..044, FR-MG-001..003

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def backfill_status(apps, schema_editor):
    """FR-MG-001: Backfill old 'active' status to 'new'."""
    Alert = apps.get_model("analytics", "Alert")
    # ACTIVE → NEW
    updated = Alert.objects.filter(status="active").update(status="new")
    # RESOLVED tetap
    if updated > 0:
        print(f"Backfilled {updated} alerts from 'active' to 'new'")


def reverse_backfill(apps, schema_editor):
    """Reverse: kembalikan status baru ke 'active'."""
    Alert = apps.get_model("analytics", "Alert")
    # Kembalikan semua status baru ke active
    Alert.objects.filter(
        status__in=["new", "acknowledged", "assigned", "reopened"]
    ).update(status="active")


class Migration(migrations.Migration):

    dependencies = [
        ("analytics", "0028_mention_location_note"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        # 1. Tambah field assignee
        migrations.AddField(
            model_name="alert",
            name="assignee",
            field=models.ForeignKey(
                null=True,
                blank=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="assigned_alerts",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        # 2. Tambah field status_changed_at
        migrations.AddField(
            model_name="alert",
            name="status_changed_at",
            field=models.DateTimeField(null=True, blank=True, db_index=True),
        ),
        # 3. Alter status field untuk tambah choices baru (max_length cukup)
        migrations.AlterField(
            model_name="alert",
            name="status",
            field=models.CharField(
                max_length=20,
                choices=[
                    ("new", "Baru"),
                    ("acknowledged", "Diakui"),
                    ("assigned", "Ditugaskan"),
                    ("resolved", "Teratasi"),
                    ("reopened", "Dibuka Kembali"),
                ],
                default="new",
            ),
        ),
        # 4. Backfill data lama
        migrations.RunPython(backfill_status, reverse_backfill),
        # 5. CheckConstraint: ASSIGNED harus punya assignee
        migrations.AddConstraint(
            model_name="alert",
            constraint=models.CheckConstraint(
                condition=~models.Q(status="assigned") | models.Q(assignee__isnull=False),
                name="assigned_must_have_assignee",
            ),
        ),
        # 6. CheckConstraint: NEW/ACKNOWLEDGED/REOPENED tidak boleh punya assignee
        migrations.AddConstraint(
            model_name="alert",
            constraint=models.CheckConstraint(
                condition=~models.Q(status__in=["new", "acknowledged", "reopened"])
                | models.Q(assignee__isnull=True),
                name="unassigned_states_no_assignee",
            ),
        ),
        # 7. Index gabungan untuk query performa
        migrations.AddIndex(
            model_name="alert",
            index=models.Index(fields=["project", "status"], name="alert_proj_status"),
        ),
        migrations.AddIndex(
            model_name="alert",
            index=models.Index(
                fields=["assignee", "status"], name="alert_assignee_status"
            ),
        ),
    ]
