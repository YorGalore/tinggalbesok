"""Test Plan 03: resolve + reopen services.

Tests FR-LC-005, FR-LC-006, OQ-02, OQ-03, OQ-08, TC-011.
"""

from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from apps.core.models import AnalystProfile, Project, Tenant
from apps.analytics.models import Alert, AlertRule, AlertTransition
from apps.analytics.services import (
    acknowledge_alert,
    assign_alert,
    resolve_alert,
    reopen_alert,
)
from apps.analytics.exceptions import (
    InvalidTransitionError,
    NoteRequiredError,
    PermissionDeniedError,
)


def set_profile(user, tenant, role, project=None):
    """Set user profile, tolerating signal-created profiles."""
    try:
        profile = AnalystProfile.objects.get(user=user)
        profile.tenant = tenant
        profile.role = role
        profile.project = project
        profile.save(update_fields=['tenant', 'role', 'project'])
    except AnalystProfile.DoesNotExist:
        profile = AnalystProfile.objects.create(user=user, tenant=tenant, role=role, project=project)
    
    # Refresh user to clear cached analyst_profile relation
    user.refresh_from_db()
    return profile


class ResolveTestCase(TestCase):
    """Test resolve_alert()."""
    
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
    
    def test_FR_LC_005_resolve_by_owner_success(self):
        """FR-LC-005: Pemilik bisa resolve dengan note."""
        # Given: alert assigned ke analyst
        alert = self._create_alert(
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst
        )
        
        # When
        before = timezone.now()
        result = resolve_alert(
            alert.id,
            self.analyst,
            note="Sudah ditindaklanjuti, insiden selesai"
        )
        after = timezone.now()
        
        # Then
        self.assertEqual(result.status, Alert.STATUS_RESOLVED)
        self.assertEqual(result.assignee, self.analyst)  # Dipertahankan
        self.assertIsNotNone(result.status_changed_at)
        
        # BUG-01 fix: resolved_at field set
        self.assertIsNotNone(result.resolved_at)
        self.assertGreaterEqual(result.resolved_at, before)
        self.assertLessEqual(result.resolved_at, after)
        
        # Audit
        trans = AlertTransition.objects.get(alert=alert)
        self.assertEqual(trans.action, AlertTransition.ACTION_RESOLVE)
        self.assertEqual(trans.from_status, Alert.STATUS_ASSIGNED)
        self.assertEqual(trans.to_status, Alert.STATUS_RESOLVED)
        self.assertEqual(trans.actor, self.analyst)
        self.assertEqual(trans.note, "Sudah ditindaklanjuti, insiden selesai")
        self.assertEqual(trans.assignee_from, self.analyst)
        self.assertEqual(trans.assignee_to, self.analyst)
    
    def test_FR_LC_005_resolve_by_coordinator_success(self):
        """FR-LC-005: Koordinator bisa resolve alert milik analis lain."""
        alert = self._create_alert(
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst
        )
        
        # Coordinator resolve (bukan pemilik)
        result = resolve_alert(
            alert.id,
            self.coordinator,
            note="Ditutup oleh koordinator"
        )
        
        self.assertEqual(result.status, Alert.STATUS_RESOLVED)
        self.assertEqual(result.assignee, self.analyst)  # Pemilik tetap tercatat
        
        trans = AlertTransition.objects.get(alert=alert)
        self.assertEqual(trans.actor, self.coordinator)
    
    def test_FR_LC_005_resolve_by_non_owner_forbidden(self):
        """FR-LC-005: Analis lain tidak bisa resolve."""
        alert = self._create_alert(
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst
        )
        
        other_analyst = User.objects.create_user(username="other", password="test")
        set_profile(other_analyst, self.tenant, AnalystProfile.ROLE_ANALYST, self.project)
        
        with self.assertRaises(PermissionDeniedError):
            resolve_alert(alert.id, other_analyst, note="Test")
        
        # Status tidak berubah
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ASSIGNED)
    
    def test_OQ_08_resolve_without_note_rejected(self):
        """OQ-08: Note wajib untuk resolve."""
        alert = self._create_alert(
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst
        )
        
        # Empty note
        with self.assertRaises(NoteRequiredError):
            resolve_alert(alert.id, self.analyst, note="")
        
        # Whitespace only
        with self.assertRaises(NoteRequiredError):
            resolve_alert(alert.id, self.analyst, note="   ")
        
        # Status tidak berubah
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ASSIGNED)
        self.assertEqual(AlertTransition.objects.filter(alert=alert).count(), 0)
    
    def test_resolve_from_new_rejected(self):
        """NEW → resolve ditolak."""
        alert = self._create_alert(status=Alert.STATUS_NEW)
        
        with self.assertRaises(InvalidTransitionError):
            resolve_alert(alert.id, self.analyst, note="Test")
    
    def test_resolve_from_acknowledged_rejected(self):
        """ACKNOWLEDGED → resolve ditolak."""
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        
        with self.assertRaises(InvalidTransitionError):
            resolve_alert(alert.id, self.analyst, note="Test")
    
    def test_resolve_viewer_forbidden(self):
        """VIEWER tidak bisa resolve."""
        alert = self._create_alert(
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst
        )
        
        with self.assertRaises(PermissionDeniedError):
            resolve_alert(alert.id, self.viewer, note="Test")


class ReopenTestCase(TestCase):
    """Test reopen_alert()."""
    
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
    
    def test_FR_LC_006_reopen_clears_assignee(self):
        """FR-LC-006 + OQ-03: Reopen mengosongkan assignee."""
        # Given: alert resolved dengan pemilik
        alert = self._create_alert(
            status=Alert.STATUS_RESOLVED,
            assignee=self.analyst,
        )
        alert.resolved_at = timezone.now()
        alert.save(update_fields=['resolved_at'])
        
        # When
        result = reopen_alert(
            alert.id,
            self.coordinator,
            note="Isu muncul lagi, perlu ditinjau ulang"
        )
        
        # Then
        self.assertEqual(result.status, Alert.STATUS_REOPENED)
        self.assertIsNone(result.assignee)  # DIKOSONGKAN
        self.assertIsNotNone(result.status_changed_at)
        
        # BUG-01 fix: resolved_at cleared
        self.assertIsNone(result.resolved_at)
        
        # Audit mencatat pemilik lama
        trans = AlertTransition.objects.get(alert=alert)
        self.assertEqual(trans.action, AlertTransition.ACTION_REOPEN)
        self.assertEqual(trans.from_status, Alert.STATUS_RESOLVED)
        self.assertEqual(trans.to_status, Alert.STATUS_REOPENED)
        self.assertEqual(trans.assignee_from, self.analyst)
        self.assertIsNone(trans.assignee_to)
        self.assertEqual(trans.note, "Isu muncul lagi, perlu ditinjau ulang")
    
    def test_OQ_02_reopen_allowed_analyst_coordinator(self):
        """OQ-02: Analis dan koordinator bisa reopen."""
        alert1 = self._create_alert(status=Alert.STATUS_RESOLVED)
        alert2 = self._create_alert(status=Alert.STATUS_RESOLVED)
        
        # Analyst bisa
        result1 = reopen_alert(alert1.id, self.analyst, note="Reopen oleh analis")
        alert1.refresh_from_db()
        self.assertEqual(alert1.status, Alert.STATUS_REOPENED)
        
        # Coordinator bisa
        result2 = reopen_alert(alert2.id, self.coordinator, note="Reopen oleh koordinator")
        alert2.refresh_from_db()
        self.assertEqual(alert2.status, Alert.STATUS_REOPENED)
    
    def test_OQ_08_reopen_without_note_rejected(self):
        """OQ-08: Note wajib untuk reopen."""
        alert = self._create_alert(status=Alert.STATUS_RESOLVED)
        
        # Empty note
        with self.assertRaises(NoteRequiredError):
            reopen_alert(alert.id, self.analyst, note="")
        
        # Whitespace only
        with self.assertRaises(NoteRequiredError):
            reopen_alert(alert.id, self.analyst, note="  ")
        
        # Status tidak berubah
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_RESOLVED)
        self.assertEqual(AlertTransition.objects.filter(alert=alert).count(), 0)
    
    def test_reopen_viewer_forbidden(self):
        """VIEWER tidak bisa reopen."""
        alert = self._create_alert(status=Alert.STATUS_RESOLVED)
        
        # Verify viewer role before test
        self.viewer.analyst_profile.refresh_from_db()
        self.assertEqual(
            self.viewer.analyst_profile.role, 
            AnalystProfile.ROLE_VIEWER,
            f"Viewer role should be 'viewer', got '{self.viewer.analyst_profile.role}'"
        )
        
        with self.assertRaises(PermissionDeniedError):
            reopen_alert(alert.id, self.viewer, note="Test")
    
    def test_reopen_from_new_rejected(self):
        """NEW → reopen ditolak."""
        alert = self._create_alert(status=Alert.STATUS_NEW)
        
        with self.assertRaises(InvalidTransitionError):
            reopen_alert(alert.id, self.analyst, note="Test")
    
    def test_reopen_from_assigned_rejected(self):
        """ASSIGNED → reopen ditolak."""
        alert = self._create_alert(
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst
        )
        
        with self.assertRaises(InvalidTransitionError):
            reopen_alert(alert.id, self.analyst, note="Test")
    
    def test_TC_011_resolved_to_assigned_directly_rejected(self):
        """TC-011: RESOLVED → ASSIGNED langsung ditolak (harus lewat REOPENED)."""
        alert = self._create_alert(status=Alert.STATUS_RESOLVED)
        
        with self.assertRaises(InvalidTransitionError):
            assign_alert(alert.id, self.coordinator, self.analyst)
        
        # Status tidak berubah
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_RESOLVED)
        
        # Harus reopen dulu, baru assign
        reopen_alert(alert.id, self.coordinator, note="Reopen")
        result = assign_alert(alert.id, self.coordinator, self.analyst)  # Sukses
        self.assertEqual(result.status, Alert.STATUS_ASSIGNED)
    
    def test_FR_AU_002_rollback_on_audit_failure(self):
        """FR-AU-002: Transaksi rollback bila audit gagal."""
        alert = self._create_alert(
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst
        )
        
        # Mock AlertTransition.objects.create untuk raise error
        with patch('apps.analytics.services.AlertTransition.objects.create') as mock_create:
            mock_create.side_effect = Exception("DB error")
            
            with self.assertRaises(Exception):
                resolve_alert(alert.id, self.analyst, note="Test")
        
        # Alert tidak berubah (rollback)
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ASSIGNED)
        self.assertEqual(AlertTransition.objects.filter(alert=alert).count(), 0)


class FullLifecycleTestCase(TestCase):
    """Test siklus lengkap NEW → RESOLVED → REOPENED → RESOLVED."""
    
    def setUp(self):
        # Tenant + Project
        self.tenant = Tenant.objects.create(name="Test Tenant")
        self.project = Project.objects.create(tenant=self.tenant, name="Test Project")
        
        # Users with profiles
        self.analyst = User.objects.create_user(username="analyst", password="test")
        set_profile(self.analyst, self.tenant, AnalystProfile.ROLE_ANALYST, self.project)
        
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
    
    def _create_alert(self, status=Alert.STATUS_NEW, assignee=None):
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
    
    def test_complete_lifecycle(self):
        """Siklus penuh: acknowledge → assign → resolve → reopen → assign → resolve."""
        # Create
        alert = self._create_alert(status=Alert.STATUS_NEW)
        
        # 1. Acknowledge
        acknowledge_alert(alert.id, self.analyst)
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ACKNOWLEDGED)
        
        # 2. Assign
        assign_alert(alert.id, self.analyst, self.analyst)
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ASSIGNED)
        self.assertEqual(alert.assignee, self.analyst)
        
        # 3. Resolve
        resolve_alert(alert.id, self.analyst, note="Selesai")
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_RESOLVED)
        self.assertEqual(alert.assignee, self.analyst)  # Dipertahankan
        
        # 4. Reopen
        reopen_alert(alert.id, self.coordinator, note="Isu muncul lagi")
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_REOPENED)
        self.assertIsNone(alert.assignee)  # Dikosongkan
        
        # 5. Assign ulang
        assign_alert(alert.id, self.coordinator, self.analyst)
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ASSIGNED)
        
        # 6. Resolve lagi
        resolve_alert(alert.id, self.analyst, note="Benar-benar selesai")
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_RESOLVED)
        
        # Audit: 6 transisi
        transitions = AlertTransition.objects.filter(alert=alert).order_by('created_at')
        self.assertEqual(transitions.count(), 6)
        
        actions = [t.action for t in transitions]
        expected = [
            AlertTransition.ACTION_ACKNOWLEDGE,
            AlertTransition.ACTION_ASSIGN,
            AlertTransition.ACTION_RESOLVE,
            AlertTransition.ACTION_REOPEN,
            AlertTransition.ACTION_ASSIGN,
            AlertTransition.ACTION_RESOLVE,
        ]
        self.assertEqual(actions, expected)
    
    def test_lifecycle_with_reassign(self):
        """Siklus dengan reassign di tengah."""
        alert = self._create_alert(status=Alert.STATUS_NEW)
        
        other_analyst = User.objects.create_user(username="other", password="test")
        set_profile(other_analyst, self.tenant, AnalystProfile.ROLE_ANALYST, self.project)
        
        # acknowledge → assign → reassign → resolve → reopen
        acknowledge_alert(alert.id, self.coordinator)
        assign_alert(alert.id, self.coordinator, self.analyst)
        
        from apps.analytics.services import reassign_alert
        reassign_alert(alert.id, self.coordinator, other_analyst, note="Redistribusi")
        
        alert.refresh_from_db()
        self.assertEqual(alert.assignee, other_analyst)
        
        resolve_alert(alert.id, other_analyst, note="Selesai")
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_RESOLVED)
        self.assertEqual(alert.assignee, other_analyst)  # Pemilik terakhir tetap tercatat
        
        reopen_alert(alert.id, self.analyst, note="Perlu review ulang")
        alert.refresh_from_db()
        self.assertIsNone(alert.assignee)
        
        # Audit
        transitions = AlertTransition.objects.filter(alert=alert).order_by('created_at')
        actions = [t.action for t in transitions]
        expected = [
            AlertTransition.ACTION_ACKNOWLEDGE,
            AlertTransition.ACTION_ASSIGN,
            AlertTransition.ACTION_REASSIGN,
            AlertTransition.ACTION_RESOLVE,
            AlertTransition.ACTION_REOPEN,
        ]
        self.assertEqual(actions, expected)
