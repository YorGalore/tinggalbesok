"""Test Plan 04: konversi alert ke Incident + War Room (F-03, F-04).

Bug class yang dijaga modul ini:
- konversi yang diam-diam mengubah status alert (DD-06) atau membuat dua Incident
  untuk satu alert (FR-IN-002);
- konversi yang menulis audit di satu sisi saja (AlertTransition tanpa IncidentEvent);
- timeline War Room yang kehilangan histori alert asal atau urutannya tidak stabil;
- IncidentEvent yang bisa diubah/dihapus sehingga audit tidak lagi tepercaya;
- Incident lama hasil auto-detect (tanpa alert) yang rusak oleh perubahan ini.

Requirement: FR-IN-001..005, FR-IN-008, FR-AU-005, DR-020, DR-021, FR-SEC-001/002.
"""

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from apps.analytics.exceptions import (
    AlreadyConvertedError,
    InvalidTransitionError,
    PermissionDeniedError,
)
from apps.analytics.models import (
    Alert,
    AlertRule,
    AlertTransition,
    Incident,
    IncidentEvent,
)
from apps.analytics.services import (
    acknowledge_alert,
    add_incident_note,
    assign_alert,
    convert_alert_to_incident,
    get_war_room_timeline,
    reopen_alert,
    resolve_alert,
)
from apps.core.models import AnalystProfile, Project, Tenant


def set_profile(user, tenant, role, project=None):
    """Set user profile, tolerating signal-created profiles."""
    try:
        profile = AnalystProfile.objects.get(user=user)
        profile.tenant = tenant
        profile.project = project
        profile.role = role
        profile.save(update_fields=["tenant", "project", "role"])
    except AnalystProfile.DoesNotExist:
        profile = AnalystProfile.objects.create(
            user=user, tenant=tenant, project=project, role=role
        )
    user.refresh_from_db()
    return profile


class WarRoomBase(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name="Tenant A")
        self.project = Project.objects.create(tenant=self.tenant, name="Project A")

        self.analyst = User.objects.create_user(username="analyst", password="x")
        set_profile(self.analyst, self.tenant, AnalystProfile.ROLE_ANALYST, self.project)
        self.coordinator = User.objects.create_user(username="coord", password="x")
        set_profile(self.coordinator, self.tenant, AnalystProfile.ROLE_TENANT_ADMIN, self.project)
        self.viewer = User.objects.create_user(username="viewer", password="x")
        set_profile(self.viewer, self.tenant, AnalystProfile.ROLE_VIEWER, self.project)
        self.super_admin = User.objects.create_user(username="superadmin", password="x")
        set_profile(self.super_admin, self.tenant, AnalystProfile.ROLE_SUPER_ADMIN, self.project)

        self.rule = AlertRule.objects.create(
            project=self.project,
            name="Rule",
            condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
            condition_summary="Rule uji",
            channel=AlertRule.CHANNEL_EMAIL,
        )

    def _create_alert(self, status=Alert.STATUS_NEW, assignee=None, project=None,
                      rule=None, title="Banjir Kulon Progo"):
        return Alert.objects.create(
            project=project or self.project,
            rule=rule or self.rule,
            status=status,
            assignee=assignee,
            severity=Alert.SEVERITY_WARNING,
            title=title,
            detail="Detail",
            triggered_at="2026-12-09T10:00:00Z",
        )


class ConvertAlertToIncidentTests(WarRoomBase):
    def test_FR_IN_001_convert_from_acknowledged_creates_incident(self):
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)

        incident = convert_alert_to_incident(
            alert.id, self.analyst, title="Insiden Banjir"
        )

        self.assertEqual(incident.alert_id, alert.id)
        self.assertEqual(incident.project_id, self.project.id)
        self.assertEqual(incident.title, "Insiden Banjir")
        self.assertEqual(incident.status, Incident.STATUS_OPEN)

    def test_FR_IN_001_default_title_comes_from_alert(self):
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        incident = convert_alert_to_incident(alert.id, self.analyst)
        self.assertEqual(incident.title, alert.title)

    def test_DD_06_convert_does_not_change_alert_status(self):
        alert = self._create_alert(
            status=Alert.STATUS_ASSIGNED, assignee=self.analyst
        )
        convert_alert_to_incident(alert.id, self.analyst)
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ASSIGNED)
        self.assertEqual(alert.assignee, self.analyst)

    def test_FR_IN_001_convert_allowed_from_reopened(self):
        alert = self._create_alert(status=Alert.STATUS_REOPENED)
        incident = convert_alert_to_incident(alert.id, self.coordinator)
        self.assertEqual(incident.alert_id, alert.id)

    def test_FR_IN_001_convert_from_new_rejected(self):
        alert = self._create_alert(status=Alert.STATUS_NEW)
        with self.assertRaises(InvalidTransitionError):
            convert_alert_to_incident(alert.id, self.analyst)
        self.assertFalse(Incident.objects.filter(alert=alert).exists())

    def test_FR_IN_001_convert_from_resolved_rejected(self):
        alert = self._create_alert(
            status=Alert.STATUS_RESOLVED, assignee=self.analyst
        )
        with self.assertRaises(InvalidTransitionError):
            convert_alert_to_incident(alert.id, self.analyst)

    def test_FR_IN_002_convert_twice_rejected(self):
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        convert_alert_to_incident(alert.id, self.analyst)
        with self.assertRaises(AlreadyConvertedError):
            convert_alert_to_incident(alert.id, self.analyst)
        self.assertEqual(Incident.objects.filter(alert=alert).count(), 1)

    def test_FR_IN_003_convert_writes_audit_on_both_sides(self):
        alert = self._create_alert(
            status=Alert.STATUS_ASSIGNED, assignee=self.analyst
        )
        incident = convert_alert_to_incident(
            alert.id, self.analyst, note="Perlu koordinasi BPBD"
        )

        transition = AlertTransition.objects.get(
            alert=alert, action=AlertTransition.ACTION_CONVERT
        )
        self.assertEqual(transition.from_status, Alert.STATUS_ASSIGNED)
        self.assertEqual(transition.to_status, Alert.STATUS_ASSIGNED)
        self.assertEqual(transition.actor, self.analyst)
        self.assertEqual(transition.note, "Perlu koordinasi BPBD")

        event = incident.events.get(kind=IncidentEvent.KIND_CONVERTED)
        self.assertIn(str(alert.id), event.description)
        self.assertEqual(event.logged_by, self.analyst.username)

    def test_FR_SEC_002_viewer_cannot_convert(self):
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        with self.assertRaises(PermissionDeniedError):
            convert_alert_to_incident(alert.id, self.viewer)
        self.assertFalse(Incident.objects.filter(alert=alert).exists())

    def test_FR_IN_001_super_admin_can_convert_alert(self):
        """FR-1A.3 / FR-IN-001: super_admin diizinkan mengonversi alert."""
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        incident = convert_alert_to_incident(alert.id, self.super_admin)
        self.assertEqual(incident.alert_id, alert.id)

    def test_FR_SEC_001_alert_of_other_tenant_is_not_found(self):
        other_tenant = Tenant.objects.create(name="Tenant B")
        other_project = Project.objects.create(tenant=other_tenant, name="Project B")
        other_rule = AlertRule.objects.create(
            project=other_project,
            name="Rule B",
            condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
            condition_summary="Rule B",
            channel=AlertRule.CHANNEL_EMAIL,
        )
        foreign = self._create_alert(
            status=Alert.STATUS_ACKNOWLEDGED, project=other_project, rule=other_rule
        )
        with self.assertRaises(Alert.DoesNotExist):
            convert_alert_to_incident(foreign.id, self.analyst)
        self.assertFalse(Incident.objects.filter(alert=foreign).exists())

    def test_BUG_02_war_room_services_reject_other_project_in_same_tenant(self):
        """BUG-02 / FR-SEC-001: analis Project A tidak bisa akses Project B dalam tenant sama."""
        project_b = Project.objects.create(tenant=self.tenant, name="Project B")
        rule_b = AlertRule.objects.create(
            project=project_b,
            name="Rule B",
            condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
            condition_summary="Rule B",
            channel=AlertRule.CHANNEL_EMAIL,
        )
        alert_b = self._create_alert(
            status=Alert.STATUS_ACKNOWLEDGED, project=project_b, rule=rule_b
        )
        incident_b = Incident.objects.create(project=project_b, title="Insiden B")

        with self.assertRaises(Alert.DoesNotExist):
            convert_alert_to_incident(alert_b.id, self.analyst)
        with self.assertRaises(Incident.DoesNotExist):
            add_incident_note(incident_b.id, self.analyst, "Menyusup lintas proyek")
        with self.assertRaises(Incident.DoesNotExist):
            get_war_room_timeline(incident_b.id, self.analyst)


class WarRoomTimelineTests(WarRoomBase):
    def test_FR_IN_004_timeline_carries_every_alert_transition(self):
        alert = self._create_alert(status=Alert.STATUS_NEW)
        acknowledge_alert(alert.id, self.analyst)
        assign_alert(alert.id, self.analyst, self.analyst)
        resolve_alert(alert.id, self.analyst, note="Selesai")
        reopen_alert(alert.id, self.coordinator, note="Muncul lagi")
        incident = convert_alert_to_incident(alert.id, self.coordinator)

        timeline = get_war_room_timeline(incident.id, self.analyst)

        # 4 transisi alert + 1 transisi CONVERT + 1 IncidentEvent CONVERTED
        self.assertEqual(len(timeline), 6)
        self.assertEqual(
            sum(1 for e in timeline if e["kind"] == "alert_transition"), 5
        )
        self.assertEqual(
            sum(1 for e in timeline if e["kind"] == "incident_event"), 1
        )

    def test_FR_IN_004_timeline_is_chronological_and_deterministic(self):
        alert = self._create_alert(status=Alert.STATUS_NEW)
        acknowledge_alert(alert.id, self.analyst)
        incident = convert_alert_to_incident(alert.id, self.analyst)
        add_incident_note(incident.id, self.analyst, "Catatan 1")
        add_incident_note(incident.id, self.analyst, "Catatan 2")

        first = get_war_room_timeline(incident.id, self.analyst)
        second = get_war_room_timeline(incident.id, self.analyst)

        stamps = [e["timestamp"] for e in first]
        self.assertEqual(stamps, sorted(stamps))
        self.assertEqual(
            [e["source_id"] for e in first], [e["source_id"] for e in second]
        )

    def test_FR_IN_008_transitions_after_convert_still_appear(self):
        alert = self._create_alert(status=Alert.STATUS_NEW)
        acknowledge_alert(alert.id, self.analyst)
        incident = convert_alert_to_incident(alert.id, self.analyst)

        assign_alert(alert.id, self.coordinator, self.analyst)

        timeline = get_war_room_timeline(incident.id, self.analyst)

        assigns = [
            e for e in timeline
            if e["kind"] == "alert_transition" and "assign" in e["title"].lower()
        ]
        converted = [e for e in timeline if e["kind"] == "incident_event"]
        self.assertEqual(len(assigns), 1)
        self.assertEqual(len(converted), 1)
        # Dibandingkan lewat timestamp, bukan posisi: dua tabel berbeda dengan
        # timestamp yang sama (resolusi jam di Windows) tidak punya urutan pasti.
        self.assertGreaterEqual(assigns[0]["timestamp"], converted[0]["timestamp"])

    def test_FR_IN_005_note_appears_in_timeline(self):
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        incident = convert_alert_to_incident(alert.id, self.analyst)

        add_incident_note(
            incident.id, self.coordinator, "Sudah menghubungi BPBD"
        )

        timeline = get_war_room_timeline(incident.id, self.analyst)
        notes = [e for e in timeline if "BPBD" in e["body"]]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["actor"], self.coordinator.username)

    def test_legacy_incident_without_alert_still_has_a_timeline(self):
        """Incident auto-detect lama (tanpa alert) tidak boleh rusak."""
        legacy = Incident.objects.create(project=self.project, title="Lama")
        IncidentEvent.objects.create(
            incident=legacy,
            kind=IncidentEvent.KIND_DETECTED,
            description="Terdeteksi otomatis",
            logged_by="sistem",
        )

        timeline = get_war_room_timeline(legacy.id, self.analyst)

        self.assertEqual(len(timeline), 1)
        self.assertEqual(timeline[0]["body"], "Terdeteksi otomatis")

    def test_FR_SEC_001_timeline_of_other_tenant_is_not_found(self):
        other_tenant = Tenant.objects.create(name="Tenant B")
        other_project = Project.objects.create(tenant=other_tenant, name="Project B")
        foreign = Incident.objects.create(project=other_project, title="Asing")
        with self.assertRaises(Incident.DoesNotExist):
            get_war_room_timeline(foreign.id, self.analyst)


class AddIncidentNoteTests(WarRoomBase):
    def test_FR_IN_005_empty_note_rejected(self):
        incident = Incident.objects.create(project=self.project, title="X")
        with self.assertRaises(ValueError):
            add_incident_note(incident.id, self.analyst, "   ")
        self.assertEqual(incident.events.count(), 0)

    def test_FR_SEC_002_viewer_cannot_add_note(self):
        incident = Incident.objects.create(project=self.project, title="X")
        with self.assertRaises(PermissionDeniedError):
            add_incident_note(incident.id, self.viewer, "Catatan")
        self.assertEqual(incident.events.count(), 0)

    def test_FR_SEC_001_note_on_other_tenant_incident_not_found(self):
        other_tenant = Tenant.objects.create(name="Tenant B")
        other_project = Project.objects.create(tenant=other_tenant, name="Project B")
        foreign = Incident.objects.create(project=other_project, title="Asing")
        with self.assertRaises(Incident.DoesNotExist):
            add_incident_note(foreign.id, self.analyst, "Catatan")
        self.assertEqual(foreign.events.count(), 0)


class IncidentEventAppendOnlyTests(WarRoomBase):
    def _event(self):
        incident = Incident.objects.create(project=self.project, title="X")
        return IncidentEvent.objects.create(
            incident=incident,
            kind=IncidentEvent.KIND_NOTE,
            description="Awal",
            logged_by="tester",
        )

    def test_FR_AU_005_event_cannot_be_modified(self):
        event = self._event()
        event.description = "Diubah"
        with self.assertRaises(ValueError):
            event.save()
        event.refresh_from_db()
        self.assertEqual(event.description, "Awal")

    def test_FR_AU_005_event_cannot_be_deleted(self):
        event = self._event()
        with self.assertRaises(ValueError):
            event.delete()
        self.assertTrue(IncidentEvent.objects.filter(pk=event.pk).exists())

    def test_DR_020_alert_has_at_most_one_incident(self):
        from django.db import IntegrityError, transaction

        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        Incident.objects.create(project=self.project, title="Satu", alert=alert)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Incident.objects.create(project=self.project, title="Dua", alert=alert)

    def test_existing_incidents_still_work_without_alert(self):
        incident = Incident.objects.create(project=self.project, title="Lama")
        self.assertIsNone(incident.alert)


class WarRoomViewTests(WarRoomBase):
    """Test view, URL, akses, isolasi tenant, dan template War Room Incident.

    Memverifikasi FR-IN-004, FR-IN-005, FR-IN-007, FR-SEC-001..004, NFR-PERF-003,
    TC-025, TC-027, TC-029, TC-040, TC-043, TC-044, TC-046.
    """

    def _create_foreign_incident(self, title="Rahasia Tenant Tetangga"):
        other_tenant = Tenant.objects.create(name="Tenant B")
        other_project = Project.objects.create(tenant=other_tenant, name="Project B")
        return Incident.objects.create(
            project=other_project,
            title=title,
            severity=Incident.SEVERITY_HIGH,
        )

    def test_FR_IN_004_war_room_get_renders_header_alert_and_combined_timeline(self):
        """Kontrol positif: tenant sendiri melihat header, info alert asal, dan timeline gabungan."""
        alert = self._create_alert(
            status=Alert.STATUS_NEW, title="Lonjakan Keluhan Air Bersih"
        )
        acknowledge_alert(alert.id, self.analyst, note="Sudah diverifikasi awal")
        incident = convert_alert_to_incident(
            alert.id, self.analyst, title="Insiden Air Bersih Wates"
        )
        add_incident_note(incident.id, self.coordinator, "Koordinasi PDAM dimulai")

        self.client.force_login(self.analyst)
        url = reverse("analytics:war_room_incident", args=[incident.pk])
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Insiden Air Bersih Wates")
        self.assertContains(response, f"Alert #{alert.id}")
        self.assertContains(response, "Lonjakan Keluhan Air Bersih")
        self.assertContains(response, "Sudah diverifikasi awal")
        self.assertContains(response, "Koordinasi PDAM dimulai")
        self.assertTrue(response.context["can_add_note"])
        self.assertContains(
            response, reverse("analytics:war_room_incident_note", args=[incident.pk])
        )

    def test_FR_IN_004_legacy_incident_without_alert_can_be_opened(self):
        """Incident auto-detect lama tanpa alert tetap bisa dibuka di War Room."""
        legacy = Incident.objects.create(
            project=self.project,
            title="Insiden Auto-Detect Jalan Rusak",
            severity=Incident.SEVERITY_MEDIUM,
        )
        IncidentEvent.objects.create(
            incident=legacy,
            kind=IncidentEvent.KIND_DETECTED,
            description="Terdeteksi otomatis dari 18 sebutan negatif.",
            logged_by="sistem",
        )

        self.client.force_login(self.analyst)
        response = self.client.get(
            reverse("analytics:war_room_incident", args=[legacy.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Insiden Auto-Detect Jalan Rusak")
        self.assertContains(response, "Terdeteksi otomatis dari 18 sebutan negatif.")

    def test_FR_IN_007_viewer_can_read_war_room_without_note_form(self):
        """Peninjau (viewer) boleh melihat War Room read-only tanpa form catatan."""
        incident = Incident.objects.create(
            project=self.project, title="Insiden Read Only"
        )
        IncidentEvent.objects.create(
            incident=incident,
            kind=IncidentEvent.KIND_NOTE,
            description="Catatan publik internal",
            logged_by="analyst",
        )

        self.client.force_login(self.viewer)
        response = self.client.get(
            reverse("analytics:war_room_incident", args=[incident.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Catatan publik internal")
        self.assertFalse(response.context["can_add_note"])
        self.assertNotContains(
            response, reverse("analytics:war_room_incident_note", args=[incident.pk])
        )

    def test_FR_SEC_001_war_room_get_rejects_foreign_tenant_with_404(self):
        """IDOR GET: incident tenant lain wajib mengembalikan 404 tanpa membocorkan data."""
        foreign = self._create_foreign_incident(title="Insiden Rahasia Tetangga")

        self.client.force_login(self.analyst)
        response = self.client.get(
            reverse("analytics:war_room_incident", args=[foreign.pk])
        )

        self.assertEqual(response.status_code, 404)
        self.assertNotContains(response, "Insiden Rahasia Tetangga", status_code=404)

    def test_FR_IN_005_analyst_post_note_persists_event_and_records_audit(self):
        """Kontrol positif POST: analis menambah catatan via service dan tercatat di audit."""
        from apps.governance.models import AuditLogEntry

        incident = Incident.objects.create(
            project=self.project, title="Insiden Banjir Sentolo"
        )
        self.client.force_login(self.analyst)

        note_url = reverse("analytics:war_room_incident_note", args=[incident.pk])
        war_room_url = reverse("analytics:war_room_incident", args=[incident.pk])
        response = self.client.post(
            note_url, {"body": "Tim BPBD sudah bergerak ke lokasi."}
        )

        self.assertRedirects(response, war_room_url)
        event = incident.events.get(kind=IncidentEvent.KIND_NOTE)
        self.assertEqual(event.description, "Tim BPBD sudah bergerak ke lokasi.")
        self.assertEqual(event.logged_by, self.analyst.username)
        self.assertTrue(
            AuditLogEntry.objects.filter(target__icontains="Insiden Banjir Sentolo").exists()
        )

    def test_FR_IN_005_empty_note_post_rejected_without_creating_event(self):
        """POST catatan kosong ditolak tanpa membuat IncidentEvent baru."""
        incident = Incident.objects.create(project=self.project, title="Insiden Kosong")
        self.client.force_login(self.analyst)

        response = self.client.post(
            reverse("analytics:war_room_incident_note", args=[incident.pk]),
            {"body": "   "},
        )

        self.assertRedirects(
            response, reverse("analytics:war_room_incident", args=[incident.pk])
        )
        self.assertEqual(incident.events.count(), 0)

    def test_FR_SEC_002_viewer_post_note_returns_403(self):
        """RBAC POST: user role viewer mendapat 403 dan tidak bisa menambah catatan."""
        incident = Incident.objects.create(project=self.project, title="Insiden A")
        self.client.force_login(self.viewer)

        response = self.client.post(
            reverse("analytics:war_room_incident_note", args=[incident.pk]),
            {"body": "Percobaan tulis oleh viewer"},
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(incident.events.count(), 0)

    def test_FR_SEC_001_post_note_to_foreign_tenant_returns_404(self):
        """IDOR POST: menebak ID incident tenant lain wajib 404 (isi maupun kosong)."""
        foreign = self._create_foreign_incident()
        self.client.force_login(self.analyst)
        note_url = reverse("analytics:war_room_incident_note", args=[foreign.pk])

        res_with_body = self.client.post(note_url, {"body": "Catatan menyusup"})
        res_empty_body = self.client.post(note_url, {"body": ""})

        self.assertEqual(res_with_body.status_code, 404)
        self.assertEqual(res_empty_body.status_code, 404)
        self.assertEqual(foreign.events.count(), 0)

    def test_FR_SEC_003_get_on_note_endpoint_returns_405(self):
        """GET pada endpoint catatan War Room ditolak dengan 405 Method Not Allowed."""
        incident = Incident.objects.create(project=self.project, title="Insiden Method")
        self.client.force_login(self.analyst)

        response = self.client.get(
            reverse("analytics:war_room_incident_note", args=[incident.pk])
        )

        self.assertEqual(response.status_code, 405)

    def test_FR_SEC_004_anonymous_user_redirected_to_login(self):
        """Pengguna anonim diarahkan ke halaman login."""
        incident = Incident.objects.create(project=self.project, title="Insiden Privat")
        response = self.client.get(
            reverse("analytics:war_room_incident", args=[incident.pk])
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.url)

    def test_insiden_detail_contains_link_to_war_room(self):
        """Halaman detail insiden menampilkan satu tautan 'Buka War Room'."""
        incident = Incident.objects.create(
            project=self.project, title="Insiden Dengan Tautan"
        )
        self.client.force_login(self.analyst)

        response = self.client.get(
            reverse("analytics:insiden_detail", args=[incident.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Buka War Room")
        self.assertContains(
            response, reverse("analytics:war_room_incident", args=[incident.pk])
        )

    def test_NFR_PERF_003_war_room_timeline_uses_constant_queries(self):
        """NFR-PERF-003 / TC-029: jumlah query War Room konstan (tanpa N+1)."""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        incident = convert_alert_to_incident(alert.id, self.analyst)

        with CaptureQueriesContext(connection) as small_ctx:
            get_war_room_timeline(incident.id, self.analyst)

        for i in range(20):
            AlertTransition.objects.create(
                alert=alert,
                action=AlertTransition.ACTION_ACKNOWLEDGE,
                from_status=Alert.STATUS_NEW,
                to_status=Alert.STATUS_ACKNOWLEDGED,
                actor=self.analyst,
                note=f"Transisi {i}",
            )
            IncidentEvent.objects.create(
                incident=incident,
                kind=IncidentEvent.KIND_NOTE,
                description=f"Catatan {i}",
                logged_by=self.analyst.username,
            )

        with CaptureQueriesContext(connection) as large_ctx:
            timeline = get_war_room_timeline(incident.id, self.analyst)

        self.assertGreaterEqual(len(timeline), 42)
        self.assertEqual(len(large_ctx), len(small_ctx))
        self.assertLessEqual(len(large_ctx), 6)

    def test_FR_IN_005_super_admin_can_view_and_post_note_in_war_room(self):
        """FR-1A.3 / FR-IN-005: super_admin (seperti akun demo) dapat membuka & mengirim catatan."""
        incident = Incident.objects.create(
            project=self.project, title="Insiden Super Admin"
        )
        self.client.force_login(self.super_admin)

        war_room_url = reverse("analytics:war_room_incident", args=[incident.pk])
        note_url = reverse("analytics:war_room_incident_note", args=[incident.pk])

        get_res = self.client.get(war_room_url)
        self.assertEqual(get_res.status_code, 200)
        self.assertTrue(get_res.context["can_add_note"])
        self.assertContains(get_res, note_url)

        post_res = self.client.post(note_url, {"body": "Catatan dari super admin"})
        self.assertRedirects(post_res, war_room_url)
        event = incident.events.get(kind=IncidentEvent.KIND_NOTE)
        self.assertEqual(event.description, "Catatan dari super admin")
        self.assertEqual(event.logged_by, self.super_admin.username)
