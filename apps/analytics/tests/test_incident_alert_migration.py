"""Migrasi 0032 (Incident.alert 1:1 + IncidentEvent.KIND_CONVERTED) harus aman maju-mundur.

Bug class yang dijaga modul ini:
- kolom atau constraint UNIQUE/FK yang tertinggal saat rollback ke 0031 di PostgreSQL
  sehingga migrasi maju ulang gagal;
- data Incident lama (auto-detect tanpa alert) atau data lintas tenant rusak/hilang
  saat siklus 0031 -> 0032 -> 0031 -> 0032;
- constraint 1:1 DR-020 pada Incident.alert gagal ditegakkan di level basis data.

Requirement: FR-MG-001, FR-MG-002, DR-020, TC-048, TC-049.
"""

from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

BEFORE = [("analytics", "0031_alert_resolved_at")]
AFTER = [("analytics", "0032_incident_alert_link")]


class IncidentAlertLinkMigrationTest(TransactionTestCase):
    """Uji migrasi 0032 maju -> mundur -> maju dengan 2 tenant terpisah."""

    def _migrate(self, target):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(target)
        return executor

    def _incident_columns(self):
        with connection.cursor() as cursor:
            return [
                col.name
                for col in connection.introspection.get_table_description(
                    cursor, "analytics_incident"
                )
            ]

    def test_FR_MG_001_002_forward_backward_forward_preserves_two_tenant_data(self):
        initial_leaves = [
            ("analytics", name)
            for app, name in MigrationExecutor(connection).loader.graph.leaf_nodes("analytics")
            if app == "analytics"
        ]

        try:
            # --- Kondisi sebelum 0032 (di 0031) pada 2 tenant berbeda ---------
            executor = self._migrate(BEFORE)
            apps_before = executor.loader.project_state(BEFORE).apps
            Tenant = apps_before.get_model("core", "Tenant")
            Project = apps_before.get_model("core", "Project")
            AlertRule = apps_before.get_model("analytics", "AlertRule")
            Alert = apps_before.get_model("analytics", "Alert")
            Incident = apps_before.get_model("analytics", "Incident")
            IncidentEvent = apps_before.get_model("analytics", "IncidentEvent")

            tenant_a = Tenant.objects.create(name="Instansi A")
            tenant_b = Tenant.objects.create(name="Instansi B")
            project_a = Project.objects.create(tenant=tenant_a, name="Proyek A")
            project_b = Project.objects.create(tenant=tenant_b, name="Proyek B")

            rule_a = AlertRule.objects.create(
                project=project_a,
                name="Aturan A",
                condition_type="volume_spike",
                condition_summary="Lonjakan A",
                channel="email",
            )
            rule_b = AlertRule.objects.create(
                project=project_b,
                name="Aturan B",
                condition_type="volume_spike",
                condition_summary="Lonjakan B",
                channel="email",
            )

            now = timezone.now()
            alert_a = Alert.objects.create(
                project=project_a,
                rule=rule_a,
                severity="warning",
                title="Alert Tenant A",
                detail="Detail A",
                triggered_at=now,
                status="acknowledged",
            )
            alert_b = Alert.objects.create(
                project=project_b,
                rule=rule_b,
                severity="critical",
                title="Alert Tenant B",
                detail="Detail B",
                triggered_at=now,
                status="acknowledged",
            )

            legacy_a = Incident.objects.create(
                project=project_a,
                title="Insiden Lama Tenant A",
                severity="high",
                status="open",
            )
            legacy_b = Incident.objects.create(
                project=project_b,
                title="Insiden Lama Tenant B",
                severity="medium",
                status="open",
            )
            IncidentEvent.objects.create(
                incident=legacy_a,
                kind="detected",
                description="Deteksi awal A",
                logged_by="sistem",
            )
            IncidentEvent.objects.create(
                incident=legacy_b,
                kind="detected",
                description="Deteksi awal B",
                logged_by="sistem",
            )

            self.assertNotIn("alert_id", self._incident_columns())

            # --- Migrasi maju: 0031 -> 0032 -----------------------------------
            executor = self._migrate(AFTER)
            self.assertIn("alert_id", self._incident_columns())

            apps_after = executor.loader.project_state(AFTER).apps
            IncidentAfter = apps_after.get_model("analytics", "Incident")
            IncidentEventAfter = apps_after.get_model("analytics", "IncidentEvent")

            # Data lama kedua tenant utuh, alert_id NULL, dan isolasi project terjaga
            self.assertEqual(IncidentAfter.objects.filter(project_id=project_a.pk).count(), 1)
            self.assertEqual(IncidentAfter.objects.filter(project_id=project_b.pk).count(), 1)
            self.assertIsNone(IncidentAfter.objects.get(pk=legacy_a.pk).alert_id)
            self.assertIsNone(IncidentAfter.objects.get(pk=legacy_b.pk).alert_id)

            # Buat Incident hasil konversi pada masing-masing tenant
            converted_a = IncidentAfter.objects.create(
                project_id=project_a.pk,
                alert_id=alert_a.pk,
                title="Insiden Konversi A",
                severity="medium",
                status="open",
            )
            converted_b = IncidentAfter.objects.create(
                project_id=project_b.pk,
                alert_id=alert_b.pk,
                title="Insiden Konversi B",
                severity="critical",
                status="open",
            )
            IncidentEventAfter.objects.create(
                incident=converted_a,
                kind="converted",
                description="Dikonversi dari alert A",
                logged_by="analis_a",
            )
            IncidentEventAfter.objects.create(
                incident=converted_b,
                kind="converted",
                description="Dikonversi dari alert B",
                logged_by="analis_b",
            )

            # DR-020: satu alert paling banyak satu Incident di level DB
            with self.assertRaises(IntegrityError), transaction.atomic():
                IncidentAfter.objects.create(
                    project_id=project_a.pk,
                    alert_id=alert_a.pk,
                    title="Duplikat Alert A",
                    severity="low",
                    status="open",
                )

            # --- Migrasi mundur: 0032 -> 0031 ---------------------------------
            executor = self._migrate(BEFORE)
            self.assertNotIn("alert_id", self._incident_columns())

            apps_down = executor.loader.project_state(BEFORE).apps
            IncidentDown = apps_down.get_model("analytics", "Incident")
            AlertDown = apps_down.get_model("analytics", "Alert")
            IncidentEventDown = apps_down.get_model("analytics", "IncidentEvent")

            # Seluruh baris kedua tenant tetap utuh dan tidak tercampur
            self.assertEqual(
                set(
                    IncidentDown.objects.filter(project_id=project_a.pk).values_list(
                        "title", flat=True
                    )
                ),
                {"Insiden Lama Tenant A", "Insiden Konversi A"},
            )
            self.assertEqual(
                set(
                    IncidentDown.objects.filter(project_id=project_b.pk).values_list(
                        "title", flat=True
                    )
                ),
                {"Insiden Lama Tenant B", "Insiden Konversi B"},
            )
            self.assertEqual(AlertDown.objects.filter(project_id=project_a.pk).count(), 1)
            self.assertEqual(AlertDown.objects.filter(project_id=project_b.pk).count(), 1)
            self.assertEqual(IncidentEventDown.objects.count(), 4)

            # --- Migrasi maju kembali: 0031 -> 0032 ---------------------------
            executor = self._migrate(AFTER)
            self.assertIn("alert_id", self._incident_columns())

            apps_again = executor.loader.project_state(AFTER).apps
            IncidentAgain = apps_again.get_model("analytics", "Incident")

            self.assertEqual(IncidentAgain.objects.count(), 4)
            self.assertEqual(
                IncidentAgain.objects.filter(project_id=project_a.pk).count(), 2
            )
            self.assertEqual(
                IncidentAgain.objects.filter(project_id=project_b.pk).count(), 2
            )

            # Pastikan kolom dan constraint UNIQUE bersih untuk penautan ulang
            relinked_a = IncidentAgain.objects.get(pk=converted_a.pk)
            relinked_a.alert_id = alert_a.pk
            relinked_a.save(update_fields=["alert_id"])
            relinked_b = IncidentAgain.objects.get(pk=converted_b.pk)
            relinked_b.alert_id = alert_b.pk
            relinked_b.save(update_fields=["alert_id"])

            self.assertEqual(IncidentAgain.objects.get(pk=converted_a.pk).alert_id, alert_a.pk)
            self.assertEqual(IncidentAgain.objects.get(pk=converted_b.pk).alert_id, alert_b.pk)
        finally:
            self._migrate(initial_leaves)
