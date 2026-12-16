"""Test Plan 08: Dashboard Beban Kerja Analis (F-06).

Bug class yang dijaga modul ini:
- agregasi beban kerja yang salah hitung per status atau mencampur data lintas tenant;
- query N+1 saat memuat profil analis dan statistik status pada dashboard;
- analis biasa atau viewer yang bisa membuka dashboard beban kerja (harus 403 sesuai SRS §9.2);
- dashboard yang gagal render saat project belum memiliki alert sama sekali (empty state).

Requirement: FR-DB-001..003, FR-SEC-001, FR-SEC-002, FR-SEC-004, TC-038.
"""

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.analytics.models import Alert, AlertRule
from apps.core.models import AnalystProfile, Project, Tenant


def set_profile(user, tenant, role, project=None):
    """Set profil user dengan aman terhadap signal auto-create AnalystProfile."""
    AnalystProfile.objects.update_or_create(
        user=user,
        defaults={"tenant": tenant, "project": project, "role": role},
    )
    user.refresh_from_db()


class WorkloadDashboardBase(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name="Pemkab Kulon Progo")
        self.project = Project.objects.create(tenant=self.tenant, name="Pantau KP")

        self.coordinator = User.objects.create_user(
            username="koordinator.kp", password="x", first_name="Budi", last_name="Santoso"
        )
        set_profile(self.coordinator, self.tenant, AnalystProfile.ROLE_TENANT_ADMIN, self.project)

        self.super_admin = User.objects.create_user(
            username="superadmin.kp", password="x", first_name="Dewi", last_name="Anjani"
        )
        set_profile(self.super_admin, self.tenant, AnalystProfile.ROLE_SUPER_ADMIN, self.project)

        self.analyst_a = User.objects.create_user(
            username="analis.alpha", password="x", first_name="Ani", last_name="Pertama"
        )
        set_profile(self.analyst_a, self.tenant, AnalystProfile.ROLE_ANALYST, self.project)

        self.analyst_b = User.objects.create_user(
            username="analis.beta", password="x", first_name="Bagus", last_name="Kedua"
        )
        set_profile(self.analyst_b, self.tenant, AnalystProfile.ROLE_ANALYST, self.project)

        self.viewer = User.objects.create_user(
            username="peninjau.kp", password="x"
        )
        set_profile(self.viewer, self.tenant, AnalystProfile.ROLE_VIEWER, self.project)

        self.rule = AlertRule.objects.create(
            project=self.project,
            name="Aturan Uji Beban Kerja",
            condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
            condition_summary="Lonjakan volume",
            channel=AlertRule.CHANNEL_EMAIL,
        )

    def _create_alert(
        self,
        *,
        status=Alert.STATUS_NEW,
        assignee=None,
        project=None,
        rule=None,
        title="Alert Uji",
    ):
        return Alert.objects.create(
            project=project or self.project,
            rule=rule or self.rule,
            severity=Alert.SEVERITY_WARNING,
            title=title,
            detail="Detail uji dashboard beban kerja",
            triggered_at=timezone.now(),
            status=status,
            assignee=assignee,
        )


class WorkloadSelectorTests(WorkloadDashboardBase):
    """Test agregasi get_workload_dashboard() di apps/analytics/selectors.py."""

    def test_FR_DB_001_aggregates_alerts_per_status_by_analyst(self):
        """FR-DB-001 / TC-038: jumlah alert per status untuk setiap analis akurat."""
        from apps.analytics.selectors import get_workload_dashboard

        # Analis A: 2 assigned, 1 resolved (total 3)
        self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst_a)
        self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst_a)
        self._create_alert(status=Alert.STATUS_RESOLVED, assignee=self.analyst_a)
        # Analis B: 1 assigned (total 1)
        self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst_b)

        data = get_workload_dashboard(self.project)

        self.assertEqual(len(data["by_analyst"]), 2)
        row_a = next(r for r in data["by_analyst"] if r["analyst"] == self.analyst_a)
        row_b = next(r for r in data["by_analyst"] if r["analyst"] == self.analyst_b)
        self.assertEqual(row_a["assigned"], 2)
        self.assertEqual(row_a["resolved"], 1)
        self.assertEqual(row_a["total"], 3)
        self.assertEqual(row_b["assigned"], 1)
        self.assertEqual(row_b["resolved"], 0)
        self.assertEqual(row_b["total"], 1)
        self.assertEqual(data["status_totals"]["assigned"], 3)
        self.assertEqual(data["status_totals"]["resolved"], 1)
        self.assertEqual(data["status_totals"]["total"], 4)

    def test_FR_DB_003_counts_unassigned_alerts_accurately(self):
        """FR-DB-003 / TC-038: alert tanpa pemilik dikelompokkan sebagai belum ditugaskan."""
        from apps.analytics.selectors import get_workload_dashboard

        self._create_alert(status=Alert.STATUS_NEW)
        self._create_alert(status=Alert.STATUS_NEW)
        self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        self._create_alert(status=Alert.STATUS_REOPENED)
        # Alert bertuan tidak masuk unassigned
        self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst_a)

        data = get_workload_dashboard(self.project)

        self.assertEqual(data["unassigned"]["new"], 2)
        self.assertEqual(data["unassigned"]["acknowledged"], 1)
        self.assertEqual(data["unassigned"]["reopened"], 1)
        self.assertEqual(data["unassigned"]["total"], 4)
        self.assertEqual(data["status_totals"]["new"], 2)
        self.assertEqual(data["status_totals"]["acknowledged"], 1)
        self.assertEqual(data["status_totals"]["reopened"], 1)
        self.assertEqual(data["status_totals"]["total"], 5)

    def test_FR_DB_001_orders_analysts_by_assigned_then_total_desc(self):
        """Analis dengan beban ASSIGNED terbanyak tampil di urutan paling atas."""
        from apps.analytics.selectors import get_workload_dashboard

        for _ in range(3):
            self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst_b)
        self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst_a)
        for _ in range(4):
            self._create_alert(status=Alert.STATUS_RESOLVED, assignee=self.analyst_a)

        data = get_workload_dashboard(self.project)

        self.assertEqual(data["by_analyst"][0]["analyst"], self.analyst_b)
        self.assertEqual(data["by_analyst"][1]["analyst"], self.analyst_a)

    def test_FR_DB_002_isolates_workload_to_own_project_only(self):
        """FR-DB-002 / FR-SEC-001: data alert tenant lain tidak pernah terhitung."""
        from apps.analytics.selectors import get_workload_dashboard

        other_tenant = Tenant.objects.create(name="Instansi Asing")
        other_project = Project.objects.create(tenant=other_tenant, name="Proyek Asing")
        other_rule = AlertRule.objects.create(
            project=other_project,
            name="Aturan Asing",
            condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
            condition_summary="Asing",
            channel=AlertRule.CHANNEL_EMAIL,
        )
        foreign_analyst = User.objects.create_user(username="analis.asing", password="x")
        set_profile(foreign_analyst, other_tenant, AnalystProfile.ROLE_ANALYST)

        self._create_alert(
            status=Alert.STATUS_ASSIGNED,
            assignee=foreign_analyst,
            project=other_project,
            rule=other_rule,
        )
        self._create_alert(
            status=Alert.STATUS_NEW,
            project=other_project,
            rule=other_rule,
        )
        self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst_a)

        data = get_workload_dashboard(self.project)

        analyst_usernames = [r["analyst"].username for r in data["by_analyst"]]
        self.assertEqual(analyst_usernames, [self.analyst_a.username])
        self.assertEqual(data["unassigned"]["total"], 0)
        self.assertEqual(data["status_totals"]["total"], 1)

    def test_FR_DB_002_constant_queries_no_n_plus_1(self):
        """FR-DB-002: jumlah query agregasi dashboard konstan (tanpa N+1)."""
        from apps.analytics.selectors import get_workload_dashboard

        self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst_a)
        self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst_b)

        with CaptureQueriesContext(connection) as small_ctx:
            get_workload_dashboard(self.project)

        for idx in range(8):
            extra = User.objects.create_user(username=f"extra.analis.{idx}", password="x")
            set_profile(extra, self.tenant, AnalystProfile.ROLE_ANALYST)
            for _ in range(3):
                self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=extra)

        with CaptureQueriesContext(connection) as large_ctx:
            data = get_workload_dashboard(self.project)

        self.assertEqual(len(data["by_analyst"]), 10)
        self.assertEqual(len(large_ctx), len(small_ctx))
        self.assertLessEqual(len(large_ctx), 4)

    def test_empty_project_returns_zero_counts_without_error(self):
        """Empty state: project tanpa alert menghasilkan nol bersih tanpa error."""
        from apps.analytics.selectors import get_workload_dashboard

        data = get_workload_dashboard(self.project)

        self.assertEqual(data["by_analyst"], [])
        self.assertEqual(data["unassigned"]["total"], 0)
        self.assertEqual(data["status_totals"]["total"], 0)

    def test_legacy_active_and_unassigned_resolved_alerts_sum_to_total(self):
        """Alert legacy status 'active' dihitung sebagai Baru dan rincian cocok dengan total."""
        from apps.analytics.selectors import get_workload_dashboard

        self._create_alert(status=Alert.STATUS_ACTIVE)
        self._create_alert(status=Alert.STATUS_NEW)
        self._create_alert(status=Alert.STATUS_RESOLVED, assignee=None)

        data = get_workload_dashboard(self.project)
        u = data["unassigned"]

        self.assertEqual(u["new"], 2)
        self.assertEqual(u["resolved"], 1)
        self.assertEqual(u["new"] + u["acknowledged"] + u["reopened"] + u["resolved"], u["total"])
        self.assertEqual(u["total"], 3)


class WorkloadDashboardViewTests(WorkloadDashboardBase):
    """Test view, RBAC, isolasi tenant, dan tampilan Dashboard Beban Kerja."""

    def test_FR_DB_001_coordinator_and_super_admin_can_view_dashboard(self):
        """FR-DB-001 / FR-1A.3: koordinator dan super_admin dapat melihat dashboard beban kerja."""
        self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst_a)
        self._create_alert(status=Alert.STATUS_NEW)
        url = reverse("analytics:workload_dashboard")

        for user in (self.coordinator, self.super_admin):
            with self.subTest(role=user.username):
                self.client.force_login(user)
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "Dashboard Beban Kerja")
                self.assertContains(response, "Belum Ditugaskan")
                self.assertContains(response, self.analyst_a.username)
                self.assertContains(
                    response, f'{reverse("analytics:alert_list")}?assignee=unassigned'
                )

    def test_FR_SEC_002_analyst_and_viewer_receive_403_on_dashboard(self):
        """FR-SEC-002 / SRS §9.2: analis biasa dan viewer ditolak dengan 403."""
        url = reverse("analytics:workload_dashboard")

        for user in (self.analyst_a, self.viewer):
            with self.subTest(role=user.username):
                self.client.force_login(user)
                response = self.client.get(url)
                self.assertEqual(response.status_code, 403)

    def test_FR_SEC_001_dashboard_hides_foreign_tenant_analysts(self):
        """FR-SEC-001: dashboard tidak menampilkan analis atau data milik tenant lain."""
        other_tenant = Tenant.objects.create(name="Instansi Tetangga")
        other_project = Project.objects.create(tenant=other_tenant, name="Proyek Tetangga")
        other_rule = AlertRule.objects.create(
            project=other_project,
            name="Aturan Tetangga",
            condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
            condition_summary="Tetangga",
            channel=AlertRule.CHANNEL_EMAIL,
        )
        foreign_analyst = User.objects.create_user(username="analis.rahasia.tetangga", password="x")
        set_profile(foreign_analyst, other_tenant, AnalystProfile.ROLE_ANALYST)
        self._create_alert(
            status=Alert.STATUS_ASSIGNED,
            assignee=foreign_analyst,
            project=other_project,
            rule=other_rule,
        )
        self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst_a)

        self.client.force_login(self.coordinator)
        response = self.client.get(reverse("analytics:workload_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.analyst_a.username)
        self.assertNotContains(response, "analis.rahasia.tetangga")

    def test_FR_SEC_004_anonymous_redirected_to_login(self):
        """FR-SEC-004: pengguna anonim diarahkan ke halaman login."""
        response = self.client.get(reverse("analytics:workload_dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.url)

    def test_alert_list_shows_workload_link_only_for_coordinator(self):
        """Tautan Dashboard Beban Kerja di daftar alert hanya tampil untuk koordinator/super_admin."""
        list_url = reverse("analytics:alert_list")
        workload_url = reverse("analytics:workload_dashboard")

        self.client.force_login(self.coordinator)
        res_coord = self.client.get(list_url)
        self.assertContains(res_coord, workload_url)

        self.client.force_login(self.analyst_a)
        res_analyst = self.client.get(list_url)
        self.assertNotContains(res_analyst, workload_url)

        self.client.force_login(self.viewer)
        res_viewer = self.client.get(list_url)
        self.assertNotContains(res_viewer, workload_url)

    def test_BUG_02_dashboard_isolates_projects_within_same_tenant(self):
        """BUG-02 / FR-DB-002: koordinator Proyek A tidak melihat beban kerja Proyek B dalam tenant sama."""
        project_b = Project.objects.create(tenant=self.tenant, name="Proyek B")
        rule_b = AlertRule.objects.create(
            project=project_b,
            name="Aturan B",
            condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
            condition_summary="B",
            channel=AlertRule.CHANNEL_EMAIL,
        )
        analyst_proj_b = User.objects.create_user(username="analis.proyek.b", password="x")
        set_profile(analyst_proj_b, self.tenant, AnalystProfile.ROLE_ANALYST, project_b)

        self._create_alert(
            status=Alert.STATUS_ASSIGNED,
            assignee=analyst_proj_b,
            project=project_b,
            rule=rule_b,
        )
        self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst_a)

        self.client.force_login(self.coordinator)
        response = self.client.get(reverse("analytics:workload_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.analyst_a.username)
        self.assertNotContains(response, "analis.proyek.b")
