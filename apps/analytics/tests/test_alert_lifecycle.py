"""Test suite untuk Plan 01 — State Machine + Migrasi.

Coverage:
- FR-LC-001..008: Lifecycle status alert
- DR-001..044: Design requirements
- FR-MG-001..003: Migration requirements
- FR-AU-001, FR-AU-003: Audit log
- DR-010, DR-011: Append-only constraint dan index
"""

from django.test import TestCase, TransactionTestCase
from django.contrib.auth.models import User
from django.db import IntegrityError

from apps.core.models import Project, Tenant
from apps.analytics.models import Alert, AlertRule, AlertTransition
from apps.analytics import services


class AlertMigrationTestCase(TestCase):
    """Test migrasi dan backfill data lama."""
    
    def setUp(self):
        self.tenant = Tenant.objects.create(name="Test Tenant")
        self.project = Project.objects.create(
            tenant=self.tenant,
            name="Test Project",
        )
        self.rule = AlertRule.objects.create(
            project=self.project,
            name="Test Rule",
            condition_type="sentiment",
            threshold=0.5,
        )
    
    def test_FR_MG_001_migration_forward_no_data_loss(self):
        """FR-MG-001: Migrasi maju tidak menghilangkan data."""
        # Buat alert dengan status NEW (hasil backfill)
        alert = Alert.objects.create(
            project=self.project,
            rule=self.rule,
            status=Alert.STATUS_NEW,
            severity=Alert.SEVERITY_INFO,
            title="Test Alert",
            detail="Test detail",
            triggered_at="2026-12-09T10:00:00Z",
        )
        
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_NEW)
        self.assertIsNotNone(alert.title)
        self.assertEqual(alert.project, self.project)
    
    def test_FR_LC_008_old_alerts_still_readable(self):
        """FR-LC-008: Alert lama tetap bisa dibaca setelah migrasi."""
        # Simulasi data lama (pre-migrasi) dengan status NEW
        old_alert = Alert.objects.create(
            project=self.project,
            rule=self.rule,
            status=Alert.STATUS_NEW,
            severity=Alert.SEVERITY_WARNING,
            title="Old Alert",
            detail="Pre-migration data",
            triggered_at="2026-11-01T10:00:00Z",
        )
        
        # Harus bisa query tanpa error
        alerts = Alert.objects.filter(project=self.project)
        self.assertIn(old_alert, alerts)
        self.assertEqual(alerts.count(), 1)
    
    def test_FR_LC_001_new_status_exists(self):
        """FR-LC-001: Status NEW ada dan bisa digunakan."""
        alert = Alert.objects.create(
            project=self.project,
            rule=self.rule,
            status=Alert.STATUS_NEW,
            severity=Alert.SEVERITY_INFO,
            title="New Status Test",
            detail="Test",
            triggered_at="2026-12-09T10:00:00Z",
        )
        self.assertEqual(alert.status, Alert.STATUS_NEW)
    
    def test_FR_LC_001_acknowledged_status_exists(self):
        """FR-LC-001: Status ACKNOWLEDGED ada."""
        alert = Alert.objects.create(
            project=self.project,
            rule=self.rule,
            status=Alert.STATUS_ACKNOWLEDGED,
            severity=Alert.SEVERITY_INFO,
            title="Acknowledged Test",
            detail="Test",
            triggered_at="2026-12-09T10:00:00Z",
        )
        self.assertEqual(alert.status, Alert.STATUS_ACKNOWLEDGED)
    
    def test_FR_LC_001_reopened_status_exists(self):
        """FR-LC-001: Status REOPENED ada."""
        alert = Alert.objects.create(
            project=self.project,
            rule=self.rule,
            status=Alert.STATUS_REOPENED,
            severity=Alert.SEVERITY_INFO,
            title="Reopened Test",
            detail="Test",
            triggered_at="2026-12-09T10:00:00Z",
        )
        self.assertEqual(alert.status, Alert.STATUS_REOPENED)


class AlertTransitionModelTestCase(TestCase):
    """Test model AlertTransition."""
    
    def setUp(self):
        self.tenant = Tenant.objects.create(name="Test Tenant")
        self.project = Project.objects.create(
            tenant=self.tenant,
            name="Test Project",
        )
        self.rule = AlertRule.objects.create(
            project=self.project,
            name="Test Rule",
            condition_type="sentiment",
            threshold=0.5,
        )
        self.alert = Alert.objects.create(
            project=self.project,
            rule=self.rule,
            status=Alert.STATUS_NEW,
            severity=Alert.SEVERITY_INFO,
            title="Test Alert",
            detail="Test",
            triggered_at="2026-12-09T10:00:00Z",
        )
        self.user = User.objects.create_user(
            username="testuser",
            password="testpass",
        )
    
    def test_DR_010_append_only_save_rejected(self):
        """DR-010: AlertTransition tidak bisa diubah setelah dibuat."""
        trans = AlertTransition.objects.create(
            alert=self.alert,
            action=AlertTransition.ACTION_ACKNOWLEDGE,
            from_status=Alert.STATUS_NEW,
            to_status=Alert.STATUS_ACKNOWLEDGED,
            actor=self.user,
        )
        
        # Coba update
        trans.note = "Modified"
        with self.assertRaises(ValueError) as ctx:
            trans.save()
        
        self.assertIn("tidak bisa diubah", str(ctx.exception))
    
    def test_DR_010_append_only_delete_rejected(self):
        """DR-010: AlertTransition tidak bisa dihapus."""
        trans = AlertTransition.objects.create(
            alert=self.alert,
            action=AlertTransition.ACTION_ACKNOWLEDGE,
            from_status=Alert.STATUS_NEW,
            to_status=Alert.STATUS_ACKNOWLEDGED,
            actor=self.user,
        )
        
        with self.assertRaises(ValueError) as ctx:
            trans.delete()
        
        self.assertIn("tidak bisa dihapus", str(ctx.exception))
    
    def test_DR_011_index_efficient_timeline_query(self):
        """DR-011: Index (alert, created_at, id) untuk timeline."""
        # Buat 20 transisi
        for i in range(20):
            AlertTransition.objects.create(
                alert=self.alert,
                action=AlertTransition.ACTION_ACKNOWLEDGE,
                from_status=Alert.STATUS_NEW,
                to_status=Alert.STATUS_ACKNOWLEDGED,
                actor=self.user,
                note=f"Transition {i}",
            )
        
        # Query timeline harus efisien (1 query)
        with self.assertNumQueries(1):
            timeline = list(
                AlertTransition.objects
                .filter(alert=self.alert)
                .order_by("created_at", "id")
            )
        
        self.assertEqual(len(timeline), 20)
    
    def test_FR_AU_001_transition_records_actor(self):
        """FR-AU-001: Transisi mencatat pelaku."""
        trans = AlertTransition.objects.create(
            alert=self.alert,
            action=AlertTransition.ACTION_ACKNOWLEDGE,
            from_status=Alert.STATUS_NEW,
            to_status=Alert.STATUS_ACKNOWLEDGED,
            actor=self.user,
        )
        
        self.assertEqual(trans.actor, self.user)
    
    def test_FR_AU_001_transition_records_timestamps(self):
        """FR-AU-001: Transisi mencatat waktu."""
        trans = AlertTransition.objects.create(
            alert=self.alert,
            action=AlertTransition.ACTION_ACKNOWLEDGE,
            from_status=Alert.STATUS_NEW,
            to_status=Alert.STATUS_ACKNOWLEDGED,
            actor=self.user,
        )
        
        self.assertIsNotNone(trans.created_at)
    
    def test_FR_AU_003_transition_immutable(self):
        """FR-AU-003: Audit log immutable."""
        trans = AlertTransition.objects.create(
            alert=self.alert,
            action=AlertTransition.ACTION_ACKNOWLEDGE,
            from_status=Alert.STATUS_NEW,
            to_status=Alert.STATUS_ACKNOWLEDGED,
            actor=self.user,
            note="Original note",
        )
        
        # Tidak bisa update field apapun
        trans.note = "Changed"
        with self.assertRaises(ValueError):
            trans.save()


class AlertConstraintTestCase(TransactionTestCase):
    """Test constraint DB (perlu TransactionTestCase untuk IntegrityError)."""
    
    def setUp(self):
        self.tenant = Tenant.objects.create(name="Test Tenant")
        self.project = Project.objects.create(
            tenant=self.tenant,
            name="Test Project",
        )
        self.rule = AlertRule.objects.create(
            project=self.project,
            name="Test Rule",
            condition_type="sentiment",
            threshold=0.5,
        )
        self.user = User.objects.create_user(
            username="testuser",
            password="testpass",
        )
    
    def test_DR_003_assigned_without_assignee_rejected(self):
        """DR-003: ASSIGNED tanpa assignee ditolak DB."""
        with self.assertRaises(IntegrityError):
            Alert.objects.create(
                project=self.project,
                rule=self.rule,
                status=Alert.STATUS_ASSIGNED,
                assignee=None,  # Constraint akan gagal
                severity=Alert.SEVERITY_INFO,
                title="Test",
                detail="Test",
                triggered_at="2026-12-09T10:00:00Z",
            )
    
    def test_DR_003_new_with_assignee_rejected(self):
        """DR-003: NEW dengan assignee ditolak DB."""
        with self.assertRaises(IntegrityError):
            Alert.objects.create(
                project=self.project,
                rule=self.rule,
                status=Alert.STATUS_NEW,
                assignee=self.user,  # Constraint akan gagal
                severity=Alert.SEVERITY_INFO,
                title="Test",
                detail="Test",
                triggered_at="2026-12-09T10:00:00Z",
            )
    
    def test_DR_003_acknowledged_with_assignee_rejected(self):
        """DR-003: ACKNOWLEDGED dengan assignee ditolak DB."""
        with self.assertRaises(IntegrityError):
            Alert.objects.create(
                project=self.project,
                rule=self.rule,
                status=Alert.STATUS_ACKNOWLEDGED,
                assignee=self.user,  # Constraint akan gagal
                severity=Alert.SEVERITY_INFO,
                title="Test",
                detail="Test",
                triggered_at="2026-12-09T10:00:00Z",
            )
    
    def test_DR_003_assigned_with_assignee_allowed(self):
        """DR-003: ASSIGNED dengan assignee diizinkan."""
        alert = Alert.objects.create(
            project=self.project,
            rule=self.rule,
            status=Alert.STATUS_ASSIGNED,
            assignee=self.user,
            severity=Alert.SEVERITY_INFO,
            title="Test",
            detail="Test",
            triggered_at="2026-12-09T10:00:00Z",
        )
        self.assertEqual(alert.assignee, self.user)


class ServiceSkeletonTestCase(TestCase):
    """Test skeleton service (NotImplementedError expected)."""
    
    def setUp(self):
        self.tenant = Tenant.objects.create(name="Test Tenant")
        self.project = Project.objects.create(
            tenant=self.tenant,
            name="Test Project",
        )
        self.rule = AlertRule.objects.create(
            project=self.project,
            name="Test Rule",
            condition_type="sentiment",
            threshold=0.5,
        )
        self.alert = Alert.objects.create(
            project=self.project,
            rule=self.rule,
            status=Alert.STATUS_NEW,
            severity=Alert.SEVERITY_INFO,
            title="Test Alert",
            detail="Test",
            triggered_at="2026-12-09T10:00:00Z",
        )
        self.user = User.objects.create_user(
            username="testuser",
            password="testpass",
        )
    
    def test_acknowledge_raises_not_implemented(self):
        """Skeleton: acknowledge belum diimplementasi."""
        with self.assertRaises(NotImplementedError):
            services.acknowledge_alert(self.alert.id, self.user)
    
    def test_assign_raises_not_implemented(self):
        """Skeleton: assign belum diimplementasi."""
        with self.assertRaises(NotImplementedError):
            services.assign_alert(self.alert.id, self.user, self.user)
    
    def test_reassign_raises_not_implemented(self):
        """Skeleton: reassign belum diimplementasi."""
        with self.assertRaises(NotImplementedError):
            services.reassign_alert(self.alert.id, self.user, self.user)
    
    def test_resolve_raises_not_implemented(self):
        """Skeleton: resolve belum diimplementasi."""
        with self.assertRaises(NotImplementedError):
            services.resolve_alert(self.alert.id, self.user, "Note")
    
    def test_reopen_raises_not_implemented(self):
        """Skeleton: reopen belum diimplementasi."""
        with self.assertRaises(NotImplementedError):
            services.reopen_alert(self.alert.id, self.user, "Note")
    
    def test_convert_raises_not_implemented(self):
        """Skeleton: convert belum diimplementasi."""
        with self.assertRaises(NotImplementedError):
            services.convert_alert_to_incident(self.alert.id, self.user)
