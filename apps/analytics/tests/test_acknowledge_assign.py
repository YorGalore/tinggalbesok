"""Test Plan 02: acknowledge + assign services.

Tests FR-LC-004, FR-AS-001-007, FR-SEC-001-002, FR-AU-001-002.
"""

import threading
from unittest import skipUnless

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase, TransactionTestCase

from apps.core.models import AnalystProfile, Project, Tenant
from apps.analytics.models import Alert, AlertRule, AlertTransition
from apps.analytics.services import acknowledge_alert, assign_alert, reassign_alert
from apps.analytics.exceptions import (
    InvalidTransitionError,
    InvalidAssigneeError,
    PermissionDeniedError,
)


def set_profile(user, tenant, role, project=None):
    """Set user profile, tolerating signal-created profiles."""
    profile, _ = AnalystProfile.objects.update_or_create(
        user=user, defaults={"tenant": tenant, "role": role, "project": project}
    )
    # Refresh user to clear cached analyst_profile relation
    user.refresh_from_db()
    return profile


class AcknowledgeTestCase(TestCase):
    """Test acknowledge_alert()."""
    
    def setUp(self):
        # Tenant + Project
        self.tenant = Tenant.objects.create(name="Test Tenant")
        self.project = Project.objects.create(tenant=self.tenant, name="Test Project")
        
        # Users with profiles
        self.analyst = User.objects.create_user(username="analyst", password="test")
        set_profile(self.analyst, self.tenant, AnalystProfile.ROLE_ANALYST, self.project)
        
        self.coordinator = User.objects.create_user(username="coordinator", password="test")
        set_profile(self.coordinator, self.tenant, AnalystProfile.ROLE_TENANT_ADMIN, self.project)
        
        self.viewer = User.objects.create_user(username="viewer", password="test")
        set_profile(self.viewer, self.tenant, AnalystProfile.ROLE_VIEWER, self.project)
        
        # AlertRule
        self.rule = AlertRule.objects.create(
            project=self.project,
            name="Test Rule",
            condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
            condition_summary="Test rule for alerts",
            channel=AlertRule.CHANNEL_EMAIL,
        )
    
    def _create_alert(self, status=Alert.STATUS_NEW, assignee=None, project=None):
        """Helper to create alert."""
        if project is None:
            project = self.project
        return Alert.objects.create(
            project=project,
            rule=self.rule,
            status=status,
            assignee=assignee,
            severity=Alert.SEVERITY_WARNING,
            title="Test Alert",
            detail="Detail",
            triggered_at="2026-12-09T10:00:00Z",
        )
    
    def test_FR_LC_004_acknowledge_success(self):
        """FR-LC-004: NEW → ACKNOWLEDGED dengan audit."""
        # Given
        alert = self._create_alert(status=Alert.STATUS_NEW)
        
        # When
        result = acknowledge_alert(alert.id, self.analyst, note="Sedang diperiksa")
        
        # Then
        self.assertEqual(result.status, Alert.STATUS_ACKNOWLEDGED)
        self.assertIsNotNone(result.status_changed_at)
        
        # Audit log
        trans = AlertTransition.objects.get(alert=alert)
        self.assertEqual(trans.action, AlertTransition.ACTION_ACKNOWLEDGE)
        self.assertEqual(trans.from_status, Alert.STATUS_NEW)
        self.assertEqual(trans.to_status, Alert.STATUS_ACKNOWLEDGED)
        self.assertEqual(trans.actor, self.analyst)
        self.assertEqual(trans.note, "Sedang diperiksa")
    
    def test_FR_LC_003_acknowledge_from_assigned_rejected(self):
        """FR-LC-003: ASSIGNED → acknowledge ditolak."""
        alert = self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst)
        
        with self.assertRaises(InvalidTransitionError):
            acknowledge_alert(alert.id, self.analyst)
        
        # Status tidak berubah
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ASSIGNED)
        
        # Tidak ada audit baru
        self.assertEqual(AlertTransition.objects.filter(alert=alert).count(), 0)
    
    def test_FR_SEC_001_acknowledge_different_tenant_404(self):
        """FR-SEC-001: Alert tenant lain → DoesNotExist (404)."""
        # Setup: alert di project lain
        other_tenant = Tenant.objects.create(name="Other Tenant")
        other_project = Project.objects.create(tenant=other_tenant, name="Other")
        other_rule = AlertRule.objects.create(
            project=other_project,
            name="Other Rule",
            condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
            condition_summary="Other rule",
            channel=AlertRule.CHANNEL_EMAIL,
        )
        alert = Alert.objects.create(
            project=other_project,
            rule=other_rule,
            status=Alert.STATUS_NEW,
            severity=Alert.SEVERITY_WARNING,
            title="Other Alert",
            detail="Detail",
            triggered_at="2026-12-09T10:00:00Z",
        )
        
        # Analyst di project berbeda
        with self.assertRaises(Alert.DoesNotExist):
            acknowledge_alert(alert.id, self.analyst)  # project-nya beda
    
    def test_FR_SEC_002_acknowledge_viewer_forbidden(self):
        """FR-SEC-002: VIEWER tidak bisa acknowledge."""
        alert = self._create_alert(status=Alert.STATUS_NEW)
        
        with self.assertRaises(PermissionDeniedError):
            acknowledge_alert(alert.id, self.viewer)
    
    def test_acknowledge_coordinator_allowed(self):
        """Coordinator bisa acknowledge."""
        alert = self._create_alert(status=Alert.STATUS_NEW)
        
        result = acknowledge_alert(alert.id, self.coordinator, note="Koordinator check")
        
        self.assertEqual(result.status, Alert.STATUS_ACKNOWLEDGED)
        trans = AlertTransition.objects.get(alert=alert)
        self.assertEqual(trans.actor, self.coordinator)
    
    def test_acknowledge_from_resolved_rejected(self):
        """RESOLVED → acknowledge ditolak."""
        alert = self._create_alert(status=Alert.STATUS_RESOLVED)
        
        with self.assertRaises(InvalidTransitionError):
            acknowledge_alert(alert.id, self.analyst)


class AssignTestCase(TestCase):
    """Test assign_alert()."""
    
    def setUp(self):
        # Tenant + Project
        self.tenant = Tenant.objects.create(name="Test Tenant")
        self.project = Project.objects.create(tenant=self.tenant, name="Test Project")
        
        # Users with profiles
        self.analyst = User.objects.create_user(username="analyst", password="test")
        set_profile(self.analyst, self.tenant, AnalystProfile.ROLE_ANALYST, self.project)
        
        self.analyst2 = User.objects.create_user(username="analyst2", password="test")
        set_profile(self.analyst2, self.tenant, AnalystProfile.ROLE_ANALYST, self.project)
        
        self.coordinator = User.objects.create_user(username="coordinator", password="test")
        set_profile(self.coordinator, self.tenant, AnalystProfile.ROLE_TENANT_ADMIN, self.project)
        
        # AlertRule
        self.rule = AlertRule.objects.create(
            project=self.project,
            name="Test Rule",
            condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
            condition_summary="Test rule for alerts",
            channel=AlertRule.CHANNEL_EMAIL,
        )
    
    def _create_alert(self, status=Alert.STATUS_ACKNOWLEDGED, assignee=None):
        """Helper to create alert."""
        return Alert.objects.create(
            project=self.project,
            rule=self.rule,
            status=status,
            assignee=assignee,
            severity=Alert.SEVERITY_WARNING,
            title="Test Alert",
            detail="Detail",
            triggered_at="2026-12-09T10:00:00Z",
        )
    
    def test_FR_AS_001_assign_self_success(self):
        """FR-AS-001: Analis assign ke diri sendiri."""
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        
        result = assign_alert(alert.id, self.analyst, self.analyst, note="Saya tangani")
        
        self.assertEqual(result.status, Alert.STATUS_ASSIGNED)
        self.assertEqual(result.assignee, self.analyst)
        
        # Audit
        trans = AlertTransition.objects.get(alert=alert)
        self.assertEqual(trans.action, AlertTransition.ACTION_ASSIGN)
        self.assertEqual(trans.assignee_to, self.analyst)
        self.assertIsNone(trans.assignee_from)
        self.assertEqual(trans.note, "Saya tangani")
    
    def test_FR_AS_002_analyst_assign_other_forbidden(self):
        """FR-AS-002: Analis tidak bisa assign ke analis lain."""
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        
        with self.assertRaises(PermissionDeniedError, msg="hanya diri sendiri"):
            assign_alert(alert.id, self.analyst, self.analyst2)
    
    def test_FR_AS_002_coordinator_assign_other_allowed(self):
        """FR-AS-002: Koordinator bisa assign ke analis mana pun."""
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        
        result = assign_alert(alert.id, self.coordinator, self.analyst)
        
        self.assertEqual(result.assignee, self.analyst)
        trans = AlertTransition.objects.get(alert=alert)
        self.assertEqual(trans.actor, self.coordinator)
        self.assertEqual(trans.assignee_to, self.analyst)
    
    def test_FR_AS_003_inactive_assignee_rejected(self):
        """FR-AS-003: Assignee nonaktif ditolak."""
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        inactive = User.objects.create_user(username="inactive", is_active=False)
        set_profile(inactive, self.tenant, AnalystProfile.ROLE_ANALYST, self.project)
        
        with self.assertRaises(InvalidAssigneeError, msg="tidak aktif"):
            assign_alert(alert.id, self.coordinator, inactive)
    
    def test_FR_AS_003_different_tenant_assignee_rejected(self):
        """FR-AS-003: Assignee beda tenant ditolak."""
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        
        # Analyst di tenant lain
        other_tenant = Tenant.objects.create(name="Other Tenant")
        other_project = Project.objects.create(tenant=other_tenant, name="Other Project")
        other_analyst = User.objects.create_user(username="other")
        set_profile(other_analyst, other_tenant, AnalystProfile.ROLE_ANALYST, other_project)
        
        with self.assertRaises(InvalidAssigneeError, msg="beda project"):
            assign_alert(alert.id, self.coordinator, other_analyst)
    
    def test_FR_AS_003_viewer_assignee_rejected(self):
        """FR-AS-003: Viewer tidak bisa jadi assignee."""
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        viewer = User.objects.create_user(username="viewer")
        set_profile(viewer, self.tenant, AnalystProfile.ROLE_VIEWER, self.project)
        
        with self.assertRaises(InvalidAssigneeError, msg="harus analis"):
            assign_alert(alert.id, self.coordinator, viewer)
    
    def test_assign_from_new_rejected(self):
        """NEW → ASSIGNED langsung ditolak (harus lewat ACKNOWLEDGED)."""
        alert = self._create_alert(status=Alert.STATUS_NEW)
        
        with self.assertRaises(InvalidTransitionError):
            assign_alert(alert.id, self.analyst, self.analyst)
    
    def test_assign_from_reopened_success(self):
        """REOPENED → ASSIGNED diizinkan."""
        alert = self._create_alert(status=Alert.STATUS_REOPENED)
        
        result = assign_alert(alert.id, self.analyst, self.analyst)
        
        self.assertEqual(result.status, Alert.STATUS_ASSIGNED)
        self.assertEqual(result.assignee, self.analyst)
    
    def test_assign_no_analyst_profile_rejected(self):
        """User tanpa AnalystProfile tidak bisa assign/be assigned."""
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        no_profile = User.objects.create_user(username="noprofile")
        
        # Delete profile created by signal
        AnalystProfile.objects.filter(user=no_profile).delete()
        
        with self.assertRaises(InvalidAssigneeError):
            assign_alert(alert.id, self.coordinator, no_profile)


class ReassignTestCase(TestCase):
    """Test reassign_alert()."""
    
    def setUp(self):
        # Tenant + Project
        self.tenant = Tenant.objects.create(name="Test Tenant")
        self.project = Project.objects.create(tenant=self.tenant, name="Test Project")
        
        # Users with profiles
        self.analyst = User.objects.create_user(username="analyst", password="test")
        set_profile(self.analyst, self.tenant, AnalystProfile.ROLE_ANALYST, self.project)
        
        self.analyst2 = User.objects.create_user(username="analyst2", password="test")
        set_profile(self.analyst2, self.tenant, AnalystProfile.ROLE_ANALYST, self.project)
        
        self.coordinator = User.objects.create_user(username="coordinator", password="test")
        set_profile(self.coordinator, self.tenant, AnalystProfile.ROLE_TENANT_ADMIN, self.project)
        
        # AlertRule
        self.rule = AlertRule.objects.create(
            project=self.project,
            name="Test Rule",
            condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
            condition_summary="Test rule for alerts",
            channel=AlertRule.CHANNEL_EMAIL,
        )
    
    def _create_alert(self, status=Alert.STATUS_ASSIGNED, assignee=None):
        """Helper to create alert."""
        return Alert.objects.create(
            project=self.project,
            rule=self.rule,
            status=status,
            assignee=assignee,
            severity=Alert.SEVERITY_WARNING,
            title="Test Alert",
            detail="Detail",
            triggered_at="2026-12-09T10:00:00Z",
        )
    
    def test_FR_AS_006_reassign_success(self):
        """FR-AS-006: Koordinator reassign ASSIGNED alert."""
        alert = self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst)
        
        result = reassign_alert(alert.id, self.coordinator, self.analyst2, note="Redistribusi")
        
        self.assertEqual(result.status, Alert.STATUS_ASSIGNED)  # Status tetap
        self.assertEqual(result.assignee, self.analyst2)
        
        # Audit
        trans = AlertTransition.objects.get(
            alert=alert,
            action=AlertTransition.ACTION_REASSIGN
        )
        self.assertEqual(trans.assignee_from, self.analyst)
        self.assertEqual(trans.assignee_to, self.analyst2)
        self.assertEqual(trans.note, "Redistribusi")
    
    def test_FR_AS_006_analyst_reassign_forbidden(self):
        """FR-AS-006: Analis tidak bisa reassign."""
        alert = self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst)
        
        with self.assertRaises(PermissionDeniedError):
            reassign_alert(alert.id, self.analyst, self.analyst2)
    
    def test_reassign_same_assignee_rejected(self):
        """Reassign ke orang yang sama ditolak."""
        alert = self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst)
        
        with self.assertRaises(InvalidAssigneeError):
            reassign_alert(alert.id, self.coordinator, self.analyst)
    
    def test_reassign_from_acknowledged_rejected(self):
        """Reassign hanya untuk ASSIGNED alert."""
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        
        with self.assertRaises(InvalidTransitionError):
            reassign_alert(alert.id, self.coordinator, self.analyst)
    
    def test_FR_AS_007_reassign_audit_tracks_assignee_change(self):
        """FR-AS-007: Reassign mencatat pemilik lama dan baru."""
        # Assign pertama
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        assign_alert(alert.id, self.coordinator, self.analyst)
        
        # Reassign
        reassign_alert(alert.id, self.coordinator, self.analyst2, note="Redistribusi")
        
        # Audit reassign
        trans = AlertTransition.objects.filter(
            alert=alert,
            action=AlertTransition.ACTION_REASSIGN
        ).first()
        
        self.assertEqual(trans.assignee_from, self.analyst)
        self.assertEqual(trans.assignee_to, self.analyst2)
        self.assertEqual(trans.note, "Redistribusi")
        
        # Total 2 transisi: ASSIGN + REASSIGN
        self.assertEqual(AlertTransition.objects.filter(alert=alert).count(), 2)


class RaceConditionTestCase(TransactionTestCase):
    """FR-AS-005: Race condition test (PostgreSQL only)."""
    
    def setUp(self):
        # Tenant + Project
        self.tenant = Tenant.objects.create(name="Test Tenant")
        self.project = Project.objects.create(tenant=self.tenant, name="Test Project")
        
        # AlertRule
        self.rule = AlertRule.objects.create(
            project=self.project,
            name="Test Rule",
            condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
            condition_summary="Test rule for alerts",
            channel=AlertRule.CHANNEL_EMAIL,
        )
    
    def _create_analyst(self, username):
        """Helper to create analyst user."""
        user = User.objects.create_user(username=username, password="test")
        set_profile(user, self.tenant, AnalystProfile.ROLE_ANALYST, self.project)
        return user
    
    def _create_alert(self, status=Alert.STATUS_ACKNOWLEDGED):
        """Helper to create alert."""
        return Alert.objects.create(
            project=self.project,
            rule=self.rule,
            status=status,
            severity=Alert.SEVERITY_WARNING,
            title="Test Alert",
            detail="Detail",
            triggered_at="2026-12-09T10:00:00Z",
        )
    
    @skipUnless(connection.vendor == 'postgresql', "Race test needs PostgreSQL")
    def test_FR_AS_005_concurrent_assign_one_wins(self):
        """FR-AS-005: Dua assign bersamaan → satu menang, satu gagal."""
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        analyst_a = self._create_analyst("analyst_a")
        analyst_b = self._create_analyst("analyst_b")
        
        results = {}
        
        def try_assign(username, analyst):
            from django.db import connection
            connection.close()  # Fresh connection per thread
            try:
                assign_alert(alert.id, analyst, analyst)
                results[username] = "success"
            except (InvalidTransitionError, Exception) as e:
                results[username] = str(e)
        
        # Jalankan bersamaan
        t1 = threading.Thread(target=try_assign, args=("a", analyst_a))
        t2 = threading.Thread(target=try_assign, args=("b", analyst_b))
        
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        
        # Tepat satu sukses
        successes = [k for k, v in results.items() if v == "success"]
        self.assertEqual(len(successes), 1, f"Tepat satu assign berhasil, got: {results}")
        
        # Alert punya tepat satu pemilik
        alert.refresh_from_db()
        self.assertIn(alert.assignee, [analyst_a, analyst_b])
        
        # Hanya satu audit ASSIGN
        assigns = AlertTransition.objects.filter(
            alert=alert,
            action=AlertTransition.ACTION_ASSIGN
        )
        self.assertEqual(assigns.count(), 1)
