"""Test Plan 06: Perluasan UI Daftar Alert, Detail Alert, dan endpoint POST aksinya.

Bug class yang dijaga modul ini:
- kebocoran data alert lintas tenant pada halaman daftar, detail, maupun endpoint POST aksi
  (IDOR 404 vs RBAC 403 tidak boleh tertukar);
- query N+1 saat merender daftar alert dengan relasi pemilik/aturan/insiden;
- tombol aksi yang muncul untuk peran/status yang tidak berhak, atau endpoint aksi yang
  menerima GET (harus 405) atau menerima POST dari viewer (harus 403);
- pesan error transisi tidak valid atau catatan kosong yang meledak menjadi HTTP 500
  alih-alih pesan Bahasa Indonesia yang jelas.

Requirement: FR-UI-001..007, FR-LC-003..006, FR-AS-001..006, FR-IN-001..002,
FR-SEC-001..004, NFR-PERF-002, TC-039..TC-046.
"""

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.analytics.models import Alert, AlertRule, AlertTransition, Incident
from apps.analytics.services import (
    acknowledge_alert,
    assign_alert,
    convert_alert_to_incident,
)
from apps.core.models import AnalystProfile, Project, Tenant
from apps.governance.models import AuditLogEntry


def set_profile(user, tenant, role, project=None):
    """Set profil user dengan aman terhadap signal auto-create AnalystProfile."""
    AnalystProfile.objects.update_or_create(
        user=user,
        defaults={"tenant": tenant, "project": project, "role": role},
    )
    user.refresh_from_db()


class AlertUIBase(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name="Pemkab Kulon Progo")
        self.project = Project.objects.create(tenant=self.tenant, name="Pantau KP")

        self.analyst = User.objects.create_user(
            username="analis.satu", password="x", first_name="Analis", last_name="Satu"
        )
        set_profile(self.analyst, self.tenant, AnalystProfile.ROLE_ANALYST, self.project)

        self.analyst_two = User.objects.create_user(
            username="analis.dua", password="x", first_name="Analis", last_name="Dua"
        )
        set_profile(self.analyst_two, self.tenant, AnalystProfile.ROLE_ANALYST, self.project)

        self.coordinator = User.objects.create_user(
            username="koordinator", password="x", first_name="Koordinator", last_name="Tim"
        )
        set_profile(self.coordinator, self.tenant, AnalystProfile.ROLE_TENANT_ADMIN, self.project)

        self.viewer = User.objects.create_user(
            username="peninjau", password="x", first_name="Peninjau", last_name="Internal"
        )
        set_profile(self.viewer, self.tenant, AnalystProfile.ROLE_VIEWER, self.project)

        self.rule = AlertRule.objects.create(
            project=self.project,
            name="Lonjakan Sentimen Negatif",
            condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
            condition_summary="Sebutan negatif melonjak",
            channel=AlertRule.CHANNEL_EMAIL,
        )

    def _create_alert(
        self,
        *,
        title="Lonjakan Keluhan Jalan Rusak",
        status=Alert.STATUS_NEW,
        assignee=None,
        severity=Alert.SEVERITY_WARNING,
        project=None,
        rule=None,
        status_changed_at=None,
    ):
        return Alert.objects.create(
            project=project or self.project,
            rule=rule or self.rule,
            severity=severity,
            title=title,
            detail="Detail peringatan untuk pengujian UI Tanggap.",
            triggered_at=timezone.now(),
            status=status,
            assignee=assignee,
            status_changed_at=status_changed_at,
        )

    def _create_foreign_alert(self, title="Alert Rahasia Tenant Tetangga"):
        other_tenant = Tenant.objects.create(name="Instansi Tetangga")
        other_project = Project.objects.create(tenant=other_tenant, name="Proyek Tetangga")
        other_rule = AlertRule.objects.create(
            project=other_project,
            name="Aturan Tetangga",
            condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
            condition_summary="Aturan asing",
            channel=AlertRule.CHANNEL_EMAIL,
        )
        return self._create_alert(
            title=title,
            status=Alert.STATUS_ACKNOWLEDGED,
            project=other_project,
            rule=other_rule,
        )


class AlertListViewTests(AlertUIBase):
    """Test daftar alert, filter, isolasi tenant, navigasi, dan performa query."""

    def test_FR_UI_001_list_shows_project_alerts_and_hides_foreign_tenant(self):
        """FR-UI-001, FR-SEC-001: daftar menampilkan alert sendiri dan menyembunyikan tenant lain."""
        self._create_alert(title="Alert Baru KP", status=Alert.STATUS_NEW)
        self._create_alert(
            title="Alert Ditugaskan KP",
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst,
        )
        self._create_foreign_alert(title="Alert Rahasia Instansi Lain")

        self.client.force_login(self.analyst)
        response = self.client.get(reverse("analytics:alert_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Alert Baru KP")
        self.assertContains(response, "Alert Ditugaskan KP")
        self.assertContains(response, self.analyst.username)
        self.assertContains(response, "Belum ditugaskan")
        self.assertNotContains(response, "Alert Rahasia Instansi Lain")

    def test_FR_UI_001_filter_by_status(self):
        """FR-UI-001: filter status menyaring daftar alert secara akurat."""
        self._create_alert(title="Status Baru Saja", status=Alert.STATUS_NEW)
        self._create_alert(
            title="Status Ditugaskan Saja",
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst,
        )

        self.client.force_login(self.analyst)
        response = self.client.get(
            reverse("analytics:alert_list"), {"status": Alert.STATUS_NEW}
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Status Baru Saja")
        self.assertNotContains(response, "Status Ditugaskan Saja")

    def test_FR_UI_001_filter_my_alerts(self):
        """FR-UI-001: filter 'Milik Saya' hanya menampilkan alert milik user login."""
        self._create_alert(
            title="Alert Milik Saya",
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst,
        )
        self._create_alert(
            title="Alert Milik Rekan",
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst_two,
        )

        self.client.force_login(self.analyst)
        response = self.client.get(reverse("analytics:alert_list"), {"assignee": "me"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Alert Milik Saya")
        self.assertNotContains(response, "Alert Milik Rekan")

    def test_FR_UI_001_filter_unassigned(self):
        """FR-UI-001: filter 'Belum Ditugaskan' menampilkan alert tanpa pemilik."""
        self._create_alert(title="Alert Tanpa Pemilik", status=Alert.STATUS_ACKNOWLEDGED)
        self._create_alert(
            title="Alert Sudah Ada Pemilik",
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst,
        )

        self.client.force_login(self.analyst)
        response = self.client.get(
            reverse("analytics:alert_list"), {"assignee": "unassigned"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Alert Tanpa Pemilik")
        self.assertNotContains(response, "Alert Sudah Ada Pemilik")

    def test_FR_UI_001_filter_by_specific_analyst(self):
        """FR-UI-001: filter pemilik berdasarkan ID analis tertentu."""
        self._create_alert(
            title="Alert Analis Dua",
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst_two,
        )
        self._create_alert(
            title="Alert Analis Satu",
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst,
        )

        self.client.force_login(self.coordinator)
        response = self.client.get(
            reverse("analytics:alert_list"), {"assignee": str(self.analyst_two.id)}
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Alert Analis Dua")
        self.assertNotContains(response, "Alert Analis Satu")

    def test_NFR_PERF_002_list_uses_constant_queries_no_n_plus_1(self):
        """NFR-PERF-002 / TC-039: jumlah query daftar alert konstan (tanpa N+1)."""
        self.client.force_login(self.analyst)
        url = reverse("analytics:alert_list")

        self._create_alert(title="Seed 1", status=Alert.STATUS_NEW)
        self._create_alert(
            title="Seed 2", status=Alert.STATUS_ASSIGNED, assignee=self.analyst
        )
        with CaptureQueriesContext(connection) as small_ctx:
            res_small = self.client.get(url)
        self.assertEqual(res_small.status_code, 200)

        for idx in range(20):
            self._create_alert(
                title=f"Alert Massal {idx}",
                status=Alert.STATUS_ASSIGNED if idx % 2 == 0 else Alert.STATUS_NEW,
                assignee=self.analyst if idx % 2 == 0 else None,
            )
        with CaptureQueriesContext(connection) as large_ctx:
            res_large = self.client.get(url)
        self.assertEqual(res_large.status_code, 200)
        self.assertEqual(len(large_ctx), len(small_ctx))

    def test_FR_SEC_004_anonymous_redirected_to_login(self):
        """FR-SEC-004 / TC-046: pengguna anonim diarahkan ke login."""
        response = self.client.get(reverse("analytics:alert_list"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.url)

    def test_sidebar_contains_peringatan_link(self):
        """Navigasi sidebar Tanggap menampilkan tautan ke daftar peringatan/alert."""
        self.client.force_login(self.analyst)
        response = self.client.get(reverse("analytics:insiden"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("analytics:alert_list"))


class AlertDetailViewTests(AlertUIBase):
    """Test halaman detail alert, riwayat transisi, tombol aksi kondisional, dan tautan War Room."""

    def test_FR_UI_003_detail_shows_alert_info_and_transition_history(self):
        """FR-UI-003: detail menampilkan informasi alert dan riwayat transisi kronologis."""
        alert = self._create_alert(title="Isu Layanan Puskesmas", status=Alert.STATUS_NEW)
        acknowledge_alert(alert.id, self.analyst, note="Sudah dicek awal")
        assign_alert(alert.id, self.analyst, self.analyst, note="Saya tindaklanjuti")

        self.client.force_login(self.analyst)
        response = self.client.get(reverse("analytics:alert_detail", args=[alert.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Isu Layanan Puskesmas")
        self.assertContains(response, self.rule.name)
        self.assertContains(response, "Sudah dicek awal")
        self.assertContains(response, "Saya tindaklanjuti")
        self.assertContains(response, self.analyst.username)

    def test_FR_UI_003_detail_links_to_war_room_and_war_room_links_back(self):
        """FR-UI-003: alert yang dikonversi menautkan ke War Room dan War Room menautkan balik."""
        alert = self._create_alert(title="Banjir Wates", status=Alert.STATUS_ACKNOWLEDGED)
        incident = convert_alert_to_incident(alert.id, self.analyst)

        self.client.force_login(self.analyst)
        detail_url = reverse("analytics:alert_detail", args=[alert.pk])
        war_room_url = reverse("analytics:war_room_incident", args=[incident.pk])

        detail_res = self.client.get(detail_url)
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, war_room_url)

        war_room_res = self.client.get(war_room_url)
        self.assertEqual(war_room_res.status_code, 200)
        self.assertEqual(war_room_res.context["alert_detail_url"], detail_url)
        self.assertContains(war_room_res, f'href="{detail_url}"')

    def test_FR_UI_002_actions_conditional_on_status_and_role(self):
        """FR-UI-002: tombol aksi hanya muncul jika sah menurut status dan peran."""
        # 1. Status NEW: analyst dapat acknowledge, viewer tidak mendapat aksi apa pun.
        alert_new = self._create_alert(status=Alert.STATUS_NEW)
        detail_new = reverse("analytics:alert_detail", args=[alert_new.pk])

        self.client.force_login(self.analyst)
        res_analyst_new = self.client.get(detail_new)
        self.assertContains(
            res_analyst_new, reverse("analytics:alert_acknowledge", args=[alert_new.pk])
        )
        self.assertNotContains(
            res_analyst_new, reverse("analytics:alert_resolve", args=[alert_new.pk])
        )
        self.assertNotContains(
            res_analyst_new, reverse("analytics:alert_convert", args=[alert_new.pk])
        )

        self.client.force_login(self.viewer)
        res_viewer_new = self.client.get(detail_new)
        self.assertNotContains(
            res_viewer_new, reverse("analytics:alert_acknowledge", args=[alert_new.pk])
        )

        # 2. Status ASSIGNED: pemilik dapat resolve & convert; analis non-pemilik tidak dapat resolve;
        #    koordinator dapat reassign & resolve.
        alert_assigned = self._create_alert(
            status=Alert.STATUS_ASSIGNED, assignee=self.analyst
        )
        detail_assigned = reverse("analytics:alert_detail", args=[alert_assigned.pk])

        self.client.force_login(self.analyst)
        res_owner = self.client.get(detail_assigned)
        self.assertContains(
            res_owner, reverse("analytics:alert_resolve", args=[alert_assigned.pk])
        )
        self.assertContains(
            res_owner, reverse("analytics:alert_convert", args=[alert_assigned.pk])
        )
        self.assertNotContains(
            res_owner, reverse("analytics:alert_assign", args=[alert_assigned.pk])
        )

        self.client.force_login(self.analyst_two)
        res_other_analyst = self.client.get(detail_assigned)
        self.assertNotContains(
            res_other_analyst,
            reverse("analytics:alert_resolve", args=[alert_assigned.pk]),
        )

        self.client.force_login(self.coordinator)
        res_coord = self.client.get(detail_assigned)
        self.assertContains(
            res_coord, reverse("analytics:alert_assign", args=[alert_assigned.pk])
        )
        self.assertContains(
            res_coord, reverse("analytics:alert_resolve", args=[alert_assigned.pk])
        )

        # 3. Status RESOLVED: analyst dapat reopen, tidak dapat convert.
        alert_resolved = self._create_alert(
            status=Alert.STATUS_RESOLVED, assignee=self.analyst
        )
        self.client.force_login(self.analyst)
        res_resolved = self.client.get(
            reverse("analytics:alert_detail", args=[alert_resolved.pk])
        )
        self.assertContains(
            res_resolved, reverse("analytics:alert_reopen", args=[alert_resolved.pk])
        )
        self.assertNotContains(
            res_resolved, reverse("analytics:alert_convert", args=[alert_resolved.pk])
        )

    def test_FR_SEC_001_detail_foreign_tenant_returns_404(self):
        """FR-SEC-001 / TC-040: detail alert tenant lain mengembalikan 404."""
        foreign = self._create_foreign_alert(title="Rahasia Detail Tetangga")
        self.client.force_login(self.analyst)
        response = self.client.get(reverse("analytics:alert_detail", args=[foreign.pk]))
        self.assertEqual(response.status_code, 404)
        self.assertNotContains(response, "Rahasia Detail Tetangga", status_code=404)

    def test_BUG_02_same_tenant_other_project_alert_hidden_and_404(self):
        """BUG-02 / FR-SEC-001: analis Project A tidak bisa melihat atau mengubah alert Project B dalam tenant sama."""
        project_b = Project.objects.create(tenant=self.tenant, name="Proyek B")
        rule_b = AlertRule.objects.create(
            project=project_b,
            name="Aturan B",
            condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
            condition_summary="B",
            channel=AlertRule.CHANNEL_EMAIL,
        )
        alert_b = self._create_alert(
            title="Alert Proyek B Rahasia",
            status=Alert.STATUS_NEW,
            project=project_b,
            rule=rule_b,
        )

        self.client.force_login(self.analyst)
        list_res = self.client.get(reverse("analytics:alert_list"))
        self.assertEqual(list_res.status_code, 200)
        self.assertNotContains(list_res, "Alert Proyek B Rahasia")

        detail_res = self.client.get(reverse("analytics:alert_detail", args=[alert_b.pk]))
        self.assertEqual(detail_res.status_code, 404)

        post_res = self.client.post(
            reverse("analytics:alert_acknowledge", args=[alert_b.pk])
        )
        self.assertEqual(post_res.status_code, 404)
        alert_b.refresh_from_db()
        self.assertEqual(alert_b.status, Alert.STATUS_NEW)

    def test_FR_UI_006_legacy_alert_without_assignee_or_status_changed_at_renders_cleanly(self):
        """FR-UI-006: alert lama tanpa assignee dan status_changed_at tampil tanpa error."""
        legacy = self._create_alert(
            title="Alert Legacy Tanpa Assignee",
            status=Alert.STATUS_NEW,
            assignee=None,
            status_changed_at=None,
        )
        self.client.force_login(self.analyst)
        response = self.client.get(reverse("analytics:alert_detail", args=[legacy.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Alert Legacy Tanpa Assignee")
        self.assertContains(response, "Belum ditugaskan")


class AlertActionEndpointsTests(AlertUIBase):
    """Test endpoint POST aksi transisi alert melalui service layer."""

    def test_FR_LC_004_post_acknowledge_transitions_alert_and_records_audit(self):
        """FR-LC-004: POST acknowledge mengubah status ke ACKNOWLEDGED dan mencatat audit."""
        alert = self._create_alert(title="Alert Untuk Acknowledge", status=Alert.STATUS_NEW)
        self.client.force_login(self.analyst)

        response = self.client.post(
            reverse("analytics:alert_acknowledge", args=[alert.pk]),
            {"note": "Sudah diketahui tim"},
        )

        self.assertRedirects(response, reverse("analytics:alert_detail", args=[alert.pk]))
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ACKNOWLEDGED)
        self.assertEqual(
            AlertTransition.objects.filter(
                alert=alert, action=AlertTransition.ACTION_ACKNOWLEDGE
            ).count(),
            1,
        )
        self.assertTrue(
            AuditLogEntry.objects.filter(target__icontains="Alert Untuk Acknowledge").exists()
        )

    def test_FR_AS_002_post_assign_self_by_analyst_succeeds(self):
        """FR-AS-001/002: analis dapat mengambil alert ACKNOWLEDGED untuk dirinya sendiri."""
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        self.client.force_login(self.analyst)

        response = self.client.post(
            reverse("analytics:alert_assign", args=[alert.pk]),
            {"assignee": str(self.analyst.pk), "note": "Saya ambil"},
        )

        self.assertRedirects(response, reverse("analytics:alert_detail", args=[alert.pk]))
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ASSIGNED)
        self.assertEqual(alert.assignee, self.analyst)

    def test_FR_AS_002_post_assign_to_other_by_analyst_returns_403(self):
        """FR-AS-002 / FR-SEC-002: analis menugaskan ke analis lain ditolak dengan 403."""
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        self.client.force_login(self.analyst)

        response = self.client.post(
            reverse("analytics:alert_assign", args=[alert.pk]),
            {"assignee": str(self.analyst_two.pk)},
        )

        self.assertEqual(response.status_code, 403)
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ACKNOWLEDGED)
        self.assertIsNone(alert.assignee)

    def test_FR_AS_006_post_assign_and_reassign_by_coordinator_succeeds(self):
        """FR-AS-002/006: koordinator dapat menugaskan dan menugaskan ulang ke analis lain."""
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        self.client.force_login(self.coordinator)
        assign_url = reverse("analytics:alert_assign", args=[alert.pk])
        detail_url = reverse("analytics:alert_detail", args=[alert.pk])

        res_assign = self.client.post(
            assign_url, {"assignee": str(self.analyst.pk), "note": "Tugas awal"}
        )
        self.assertRedirects(res_assign, detail_url)
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ASSIGNED)
        self.assertEqual(alert.assignee, self.analyst)

        res_reassign = self.client.post(
            assign_url, {"assignee": str(self.analyst_two.pk), "note": "Alih tugas"}
        )
        self.assertRedirects(res_reassign, detail_url)
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ASSIGNED)
        self.assertEqual(alert.assignee, self.analyst_two)
        reassign_tx = AlertTransition.objects.get(
            alert=alert, action=AlertTransition.ACTION_REASSIGN
        )
        self.assertEqual(reassign_tx.assignee_from, self.analyst)
        self.assertEqual(reassign_tx.assignee_to, self.analyst_two)

    def test_FR_LC_005_post_resolve_requires_note_and_enforces_ownership(self):
        """FR-LC-005 / FR-SEC-002: resolve wajib catatan dan hanya boleh pemilik/koordinator."""
        alert = self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst)
        resolve_url = reverse("analytics:alert_resolve", args=[alert.pk])
        detail_url = reverse("analytics:alert_detail", args=[alert.pk])

        # Non-pemilik analis → 403
        self.client.force_login(self.analyst_two)
        res_other = self.client.post(resolve_url, {"note": "Coba tutup punya orang"})
        self.assertEqual(res_other.status_code, 403)

        # Pemilik dengan catatan kosong → ditolak, status tetap ASSIGNED
        self.client.force_login(self.analyst)
        res_empty = self.client.post(resolve_url, {"note": "   "}, follow=True)
        self.assertRedirects(res_empty, detail_url)
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ASSIGNED)

        # Pemilik dengan catatan valid → RESOLVED
        res_ok = self.client.post(resolve_url, {"note": "Sudah ditangani OPD terkait"})
        self.assertRedirects(res_ok, detail_url)
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_RESOLVED)
        self.assertEqual(alert.assignee, self.analyst)

    def test_FR_LC_006_post_reopen_requires_note_and_clears_assignee(self):
        """FR-LC-006: reopen wajib catatan dan mengosongkan pemilik."""
        alert = self._create_alert(status=Alert.STATUS_RESOLVED, assignee=self.analyst)
        reopen_url = reverse("analytics:alert_reopen", args=[alert.pk])
        detail_url = reverse("analytics:alert_detail", args=[alert.pk])

        self.client.force_login(self.analyst)
        res_empty = self.client.post(reopen_url, {"note": ""})
        self.assertRedirects(res_empty, detail_url)
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_RESOLVED)

        res_ok = self.client.post(reopen_url, {"note": "Isu muncul kembali di media"})
        self.assertRedirects(res_ok, detail_url)
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_REOPENED)
        self.assertIsNone(alert.assignee)

    def test_FR_IN_001_post_convert_creates_incident_and_redirects_to_war_room(self):
        """FR-IN-001/002: POST convert membuat Incident, redirect ke War Room, dan tolak konversi ganda."""
        alert = self._create_alert(
            title="Eskalasi Banjir", status=Alert.STATUS_ACKNOWLEDGED
        )
        convert_url = reverse("analytics:alert_convert", args=[alert.pk])

        self.client.force_login(self.analyst)
        res_first = self.client.post(
            convert_url, {"title": "Insiden Banjir Sentolo", "note": "Butuh War Room"}
        )

        incident = Incident.objects.get(alert=alert)
        self.assertRedirects(
            res_first, reverse("analytics:war_room_incident", args=[incident.pk])
        )
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ACKNOWLEDGED)

        # Konversi kedua → redirect balik ke detail dengan pesan error, jumlah Incident tetap 1
        res_second = self.client.post(convert_url, follow=True)
        self.assertRedirects(
            res_second, reverse("analytics:alert_detail", args=[alert.pk])
        )
        self.assertEqual(Incident.objects.filter(alert=alert).count(), 1)

    def test_FR_UI_005_invalid_transition_shows_clear_indonesian_error(self):
        """FR-UI-005 / FR-LC-003: transisi tidak valid mengembalikan pesan Bahasa Indonesia jelas."""
        alert = self._create_alert(status=Alert.STATUS_RESOLVED, assignee=self.analyst)
        self.client.force_login(self.analyst)

        response = self.client.post(
            reverse("analytics:alert_acknowledge", args=[alert.pk]),
            follow=True,
        )

        self.assertRedirects(response, reverse("analytics:alert_detail", args=[alert.pk]))
        messages_list = [str(m) for m in response.context["messages"]]
        self.assertTrue(any("Tidak bisa" in msg for msg in messages_list))
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_RESOLVED)
        self.assertEqual(AlertTransition.objects.filter(alert=alert).count(), 0)

    def test_FR_SEC_002_viewer_post_to_all_action_endpoints_returns_403(self):
        """FR-SEC-002 / TC-043: viewer tidak bisa memanggil endpoint POST aksi mana pun."""
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        self.client.force_login(self.viewer)

        action_names = [
            "analytics:alert_acknowledge",
            "analytics:alert_assign",
            "analytics:alert_resolve",
            "analytics:alert_reopen",
            "analytics:alert_convert",
        ]
        for url_name in action_names:
            with self.subTest(endpoint=url_name):
                res = self.client.post(
                    reverse(url_name, args=[alert.pk]),
                    {"note": "Percobaan viewer", "assignee": str(self.analyst.pk)},
                )
                self.assertEqual(res.status_code, 403)
        self.assertEqual(AlertTransition.objects.filter(alert=alert).count(), 0)

    def test_FR_SEC_001_foreign_tenant_post_to_all_action_endpoints_returns_404(self):
        """FR-SEC-001 / TC-040: POST aksi pada alert tenant lain wajib 404."""
        foreign = self._create_foreign_alert()
        self.client.force_login(self.coordinator)

        action_names = [
            "analytics:alert_acknowledge",
            "analytics:alert_assign",
            "analytics:alert_resolve",
            "analytics:alert_reopen",
            "analytics:alert_convert",
        ]
        for url_name in action_names:
            with self.subTest(endpoint=url_name):
                res = self.client.post(
                    reverse(url_name, args=[foreign.pk]),
                    {"note": "Percobaan lintas tenant", "assignee": str(self.analyst.pk)},
                )
                self.assertEqual(res.status_code, 404)
        foreign.refresh_from_db()
        self.assertEqual(foreign.status, Alert.STATUS_ACKNOWLEDGED)
        self.assertEqual(AlertTransition.objects.filter(alert=foreign).count(), 0)

    def test_FR_SEC_003_get_on_all_action_endpoints_returns_405(self):
        """FR-SEC-003 / TC-044: GET pada endpoint aksi mutasi wajib ditolak dengan 405."""
        alert = self._create_alert(status=Alert.STATUS_NEW)
        self.client.force_login(self.coordinator)

        action_names = [
            "analytics:alert_acknowledge",
            "analytics:alert_assign",
            "analytics:alert_resolve",
            "analytics:alert_reopen",
            "analytics:alert_convert",
        ]
        for url_name in action_names:
            with self.subTest(endpoint=url_name):
                res = self.client.get(reverse(url_name, args=[alert.pk]))
                self.assertEqual(res.status_code, 405)
