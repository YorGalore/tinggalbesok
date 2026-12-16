"""Test BUG-02 fix: Cross-project access within tenant.

Security test to ensure analysts cannot access alerts from other projects
within the same tenant.
"""

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from apps.core.models import AnalystProfile, Project, Tenant
from apps.analytics.models import Alert, AlertRule, AlertTransition
from apps.analytics.services import acknowledge_alert


def set_profile(user, tenant, role, project=None):
    """Set user profile, tolerating signal-created profiles."""
    try:
        profile = AnalystProfile.objects.get(user=user)
        profile.tenant = tenant
        profile.role = role
        profile.project = project
        profile.save(update_fields=['tenant', 'role', 'project'])
    except AnalystProfile.DoesNotExist:
        profile = AnalystProfile.objects.create(
            user=user, tenant=tenant, role=role, project=project
        )
    
    # Refresh user to clear cached analyst_profile relation
    user.refresh_from_db()
    return profile


class TenantIsolationTestCase(TestCase):
    """Security test: cross-project access within tenant."""
    
    def test_BUG_02_analyst_cannot_access_other_project_alert(self):
        """BUG-02 fix: Analyst di ProjectA tidak bisa akses alert ProjectB."""
        # Setup: 1 tenant, 2 projects
        tenant = Tenant.objects.create(name="Pemda XYZ")
        project_a = Project.objects.create(tenant=tenant, name="Pilkada")
        project_b = Project.objects.create(tenant=tenant, name="APBD")
        
        # Analyst di ProjectA
        analyst_a = User.objects.create_user(username="analyst_a")
        set_profile(
            analyst_a,
            tenant=tenant,
            role=AnalystProfile.ROLE_ANALYST,
            project=project_a
        )
        
        # Alert di ProjectB
        rule_b = AlertRule.objects.create(
            project=project_b,
            name="Rule B",
            condition_type="volume_spike",
            condition_summary="Test",
            channel="email",
        )
        alert_b = Alert.objects.create(
            project=project_b,
            rule=rule_b,
            status=Alert.STATUS_NEW,
            severity="warning",
            title="Alert B",
            detail="Test",
            triggered_at=timezone.now(),
        )
        
        # Attack: Analyst A coba acknowledge Alert B
        with self.assertRaises(Alert.DoesNotExist):
            acknowledge_alert(alert_b.id, analyst_a)
        
        # Alert B status tidak berubah
        alert_b.refresh_from_db()
        self.assertEqual(alert_b.status, Alert.STATUS_NEW)
        
        # Tidak ada audit trail (gagal sebelum transisi)
        self.assertEqual(AlertTransition.objects.filter(alert=alert_b).count(), 0)
    
    def test_analyst_can_access_own_project_alert(self):
        """Analyst bisa akses alert dari project sendiri."""
        tenant = Tenant.objects.create(name="Pemda ABC")
        project_a = Project.objects.create(tenant=tenant, name="Project A")
        
        analyst = User.objects.create_user(username="analyst")
        set_profile(
            analyst,
            tenant=tenant,
            role=AnalystProfile.ROLE_ANALYST,
            project=project_a
        )
        
        rule = AlertRule.objects.create(
            project=project_a,
            name="Rule A",
            condition_type="volume_spike",
            condition_summary="Test",
            channel="email",
        )
        alert = Alert.objects.create(
            project=project_a,
            rule=rule,
            status=Alert.STATUS_NEW,
            severity="warning",
            title="Alert A",
            detail="Test",
            triggered_at=timezone.now(),
        )
        
        # Should succeed
        result = acknowledge_alert(alert.id, analyst)
        
        self.assertEqual(result.status, Alert.STATUS_ACKNOWLEDGED)
        self.assertEqual(AlertTransition.objects.filter(alert=alert).count(), 1)
    
    def test_cross_tenant_isolation(self):
        """Analyst tidak bisa akses alert dari tenant lain."""
        tenant1 = Tenant.objects.create(name="Tenant 1")
        tenant2 = Tenant.objects.create(name="Tenant 2")
        
        project1 = Project.objects.create(tenant=tenant1, name="Project 1")
        project2 = Project.objects.create(tenant=tenant2, name="Project 2")
        
        analyst1 = User.objects.create_user(username="analyst1")
        set_profile(
            analyst1,
            tenant=tenant1,
            role=AnalystProfile.ROLE_ANALYST,
            project=project1
        )
        
        # Alert di tenant2
        rule2 = AlertRule.objects.create(
            project=project2,
            name="Rule 2",
            condition_type="volume_spike",
            condition_summary="Test",
            channel="email",
        )
        alert2 = Alert.objects.create(
            project=project2,
            rule=rule2,
            status=Alert.STATUS_NEW,
            severity="warning",
            title="Alert 2",
            detail="Test",
            triggered_at=timezone.now(),
        )
        
        # Cross-tenant access should fail
        with self.assertRaises(Alert.DoesNotExist):
            acknowledge_alert(alert2.id, analyst1)
        
        alert2.refresh_from_db()
        self.assertEqual(alert2.status, Alert.STATUS_NEW)
