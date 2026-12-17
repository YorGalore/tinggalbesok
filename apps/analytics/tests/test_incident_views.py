import re
from datetime import timedelta
from html import unescape

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.analytics import escalation, incidents
from apps.analytics.models import (
    AttributionTarget, Category, Incident, IncidentEvent, Issue, IssueLabel,
        Mention, MentionAttribution, MentionRawPayload, OPD, SubCategory,
)
from apps.core.models import AnalystProfile, Platform, Project, Province, Regency, Tenant


class IncidentBoardAccessTest(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name="Instansi A")
        self.project = Project.objects.create(tenant=self.tenant, name="Proyek A")
        user = get_user_model().objects.create_user(username="analis", password="rahasia123")
        # A post_save signal already auto-creates a profile for a new user when a
        # Tenant exists, so create() would violate the OneToOne constraint. Every
        # other test module in this codebase uses update_or_create here.
        AnalystProfile.objects.update_or_create(
            user=user,
            defaults={"tenant": self.tenant, "role": AnalystProfile.ROLE_ANALYST},
        )
        self.client.force_login(user)

    def test_board_lists_confirmed_incidents(self):
        Incident.objects.create(
            project=self.project, title="Jalan Rusak", severity=Incident.SEVERITY_HIGH,
            is_confirmed=True,
        )
        response = self.client.get(reverse("analytics:insiden"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Jalan Rusak")

    def test_board_hides_another_tenants_incidents(self):
        other = Tenant.objects.create(name="Instansi B")
        other_project = Project.objects.create(tenant=other, name="Proyek B")
        Incident.objects.create(
            project=other_project, title="Rahasia Tetangga",
            severity=Incident.SEVERITY_HIGH, is_confirmed=True,
        )
        response = self.client.get(reverse("analytics:insiden"))
        self.assertNotContains(response, "Rahasia Tetangga")

    def test_board_separates_candidates_from_confirmed(self):
        Incident.objects.create(
            project=self.project, title="Sudah Dikonfirmasi",
            severity=Incident.SEVERITY_HIGH, is_confirmed=True,
        )
        Incident.objects.create(
            project=self.project, title="Masih Kandidat",
            severity=Incident.SEVERITY_LOW, is_confirmed=False,
        )
        response = self.client.get(reverse("analytics:insiden"))
        self.assertEqual(len(response.context["board"]["confirmed"]), 1)
        self.assertEqual(len(response.context["board"]["candidates"]), 1)

    def test_board_never_hides_a_still_open_incident_regardless_of_age(self):
        # Fix 3: the window filter must not silently drop unresolved work — the
        # worst failure mode for a board meant to surface it.
        old = timezone.now() - timedelta(days=30)
        still_open = Incident.objects.create(
            project=self.project, title="Insiden Lama Masih Terbuka",
            severity=Incident.SEVERITY_HIGH, status=Incident.STATUS_OPEN,
        )
        Incident.objects.filter(pk=still_open.pk).update(created_at=old)
        old_closed = Incident.objects.create(
            project=self.project, title="Insiden Lama Sudah Ditutup",
            severity=Incident.SEVERITY_HIGH, status=Incident.STATUS_CLOSED,
        )
        Incident.objects.filter(pk=old_closed.pk).update(created_at=old)

        response = self.client.get(reverse("analytics:insiden"))

        self.assertContains(response, "Insiden Lama Masih Terbuka")
        self.assertNotContains(response, "Insiden Lama Sudah Ditutup")

    def test_board_filters_by_severity(self):
        Incident.objects.create(
            project=self.project, title="Kritis", severity=Incident.SEVERITY_CRITICAL,
            is_confirmed=True,
        )
        Incident.objects.create(
            project=self.project, title="Ringan", severity=Incident.SEVERITY_LOW,
            is_confirmed=True,
        )
        response = self.client.get(reverse("analytics:insiden"), {"severity": "critical"})
        self.assertContains(response, "Kritis")
        self.assertNotContains(response, ">Ringan<")


class IncidentActionTest(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name="Instansi A")
        self.project = Project.objects.create(tenant=self.tenant, name="Proyek A")
        user = get_user_model().objects.create_user(
            username="operator", password="rahasia123", first_name="Operator", last_name="Satu"
        )
        # A post_save signal already auto-creates a profile for a new user when a
        # Tenant exists, so create() would violate the OneToOne constraint. Every
        # other test module in this codebase uses update_or_create here.
        AnalystProfile.objects.update_or_create(
            user=user,
            defaults={"tenant": self.tenant, "role": AnalystProfile.ROLE_ANALYST},
        )
        self.client.force_login(user)
        self.opd = OPD.objects.create(
            project=self.project, name="Dinas Pekerjaan Umum", slug="pu", abbr="PU"
        )
        self.incident = Incident.objects.create(
            project=self.project, title="Jalan Rusak", severity=Incident.SEVERITY_HIGH,
        )

    def test_promote_confirms_the_candidate(self):
        response = self.client.post(
            reverse("analytics:insiden_promote", args=[self.incident.pk])
        )
        self.assertEqual(response.status_code, 302)
        self.incident.refresh_from_db()
        self.assertTrue(self.incident.is_confirmed)

    def test_assign_records_the_acting_user_not_the_system(self):
        self.client.post(
            reverse("analytics:insiden_assign", args=[self.incident.pk]),
            {"opd": self.opd.pk},
        )
        self.incident.refresh_from_db()
        self.assertEqual(self.incident.assigned_opd, self.opd)
        event = self.incident.events.filter(kind=IncidentEvent.KIND_ASSIGNED).last()
        self.assertEqual(event.logged_by, "Operator Satu")

    def test_invalid_transition_is_refused_without_a_server_error(self):
        response = self.client.post(
            reverse("analytics:insiden_status", args=[self.incident.pk]),
            {"status": Incident.STATUS_RESOLVED}, follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.incident.refresh_from_db()
        self.assertEqual(self.incident.status, Incident.STATUS_OPEN)

    def test_generate_response_creates_draft_and_logs_event(self):
        from apps.governance.models import RegulatoryDocument
        RegulatoryDocument.objects.create(
            title="Standar Pelayanan Minimal Jalan",
            source_ref="Permen PU No. 1/2014",
            body="Jalan rusak berlubang wajib diperbaiki oleh penyelenggara jalan.",
        )
        response = self.client.post(
            reverse("analytics:insiden_response_generate", args=[self.incident.pk])
        )
        self.assertEqual(response.status_code, 302)
        self.incident.refresh_from_db()
        self.assertIn("Permen PU No. 1/2014", self.incident.draft_response)
        event = self.incident.events.filter(
            kind=IncidentEvent.KIND_RESPONSE_DRAFTED
        ).last()
        self.assertEqual(event.logged_by, "Operator Satu")

    def test_save_response_persists_edited_text(self):
        response = self.client.post(
            reverse("analytics:insiden_response_save", args=[self.incident.pk]),
            {"draft_response": "Tanggapan resmi hasil suntingan."},
        )
        self.assertEqual(response.status_code, 302)
        self.incident.refresh_from_db()
        self.assertEqual(self.incident.draft_response, "Tanggapan resmi hasil suntingan.")

    def test_save_response_rejects_empty_text(self):
        self.client.post(
            reverse("analytics:insiden_response_save", args=[self.incident.pk]),
            {"draft_response": "   "},
        )
        self.incident.refresh_from_db()
        self.assertEqual(self.incident.draft_response, "")

    def test_generate_response_rejects_another_tenants_incident(self):
        other = Tenant.objects.create(name="Instansi B")
        other_project = Project.objects.create(tenant=other, name="Proyek B")
        foreign = Incident.objects.create(
            project=other_project, title="Milik Tetangga", severity=Incident.SEVERITY_LOW,
        )
        response = self.client.post(
            reverse("analytics:insiden_response_generate", args=[foreign.pk])
        )
        self.assertEqual(response.status_code, 404)

    def test_actions_reject_another_tenants_incident(self):
        other = Tenant.objects.create(name="Instansi B")
        other_project = Project.objects.create(tenant=other, name="Proyek B")
        foreign = Incident.objects.create(
            project=other_project, title="Milik Tetangga", severity=Incident.SEVERITY_LOW,
        )
        response = self.client.post(
            reverse("analytics:insiden_promote", args=[foreign.pk])
        )
        self.assertEqual(response.status_code, 404)
        foreign.refresh_from_db()
        self.assertFalse(foreign.is_confirmed)

    def test_detail_page_shows_narrative_and_timeline(self):
        self.incident.ai_summary = "Ringkasan terukur."
        self.incident.save()
        incidents_url = reverse("analytics:insiden_detail", args=[self.incident.pk])
        response = self.client.get(incidents_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ringkasan terukur.")

    def test_detail_page_only_offers_legal_status_transitions(self):
        # Fix 5: from `open`, only `assigned` and `closed` are legal; the picker
        # must not offer `resolved` (or `in_progress`) at all.
        response = self.client.get(
            reverse("analytics:insiden_detail", args=[self.incident.pk])
        )
        self.assertEqual(self.incident.status, Incident.STATUS_OPEN)
        allowed_values = [value for value, _label in response.context["allowed_status_choices"]]
        self.assertEqual(set(allowed_values), {Incident.STATUS_ASSIGNED, Incident.STATUS_CLOSED})
        self.assertNotContains(response, f'value="{Incident.STATUS_RESOLVED}"')

    def test_detail_rejects_another_tenants_incident(self):
        other = Tenant.objects.create(name="Instansi B")
        other_project = Project.objects.create(tenant=other, name="Proyek B")
        foreign = Incident.objects.create(
            project=other_project, title="Milik Tetangga", severity=Incident.SEVERITY_LOW,
        )
        response = self.client.get(reverse("analytics:insiden_detail", args=[foreign.pk]))
        self.assertEqual(response.status_code, 404)

    def test_detail_shows_compose_button_when_no_draft_response(self):
        url = reverse("analytics:insiden_detail", args=[self.incident.pk])
        response = self.client.get(url)
        self.assertContains(response, "Susun draf tanggapan")

    def test_detail_renders_existing_draft_response_and_sources(self):
        from apps.governance.models import RegulatoryDocument
        RegulatoryDocument.objects.create(
            title="Standar Pelayanan Minimal Jalan",
            source_ref="Permen PU No. 1/2014",
            body="Jalan rusak berlubang wajib diperbaiki oleh penyelenggara jalan.",
        )
        incidents.generate_response(self.incident, by="Operator Satu")
        url = reverse("analytics:insiden_detail", args=[self.incident.pk])
        response = self.client.get(url)
        self.assertContains(response, "Draf Tanggapan")
        self.assertContains(response, "Permen PU No. 1/2014")
        self.assertContains(response, "Susun ulang")

    def test_detail_renders_draft_with_no_sources_when_corpus_empty(self):
        # When the regulatory corpus is empty, generate_response produces a draft
        # with the no-fabrication line but response_regulatory_context remains [].
        # The template guards the sources list with {% if %}, so it should not
        # render, but the draft text with its embedded disclaimer must still appear.
        incidents.generate_response(self.incident, by="Operator Satu")
        url = reverse("analytics:insiden_detail", args=[self.incident.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Draf Tanggapan")
        self.assertContains(response, "Tidak ditemukan rujukan regulasi")
        self.assertNotContains(response, "Rujukan terambil")


class IncidentWriteAccessTest(TestCase):
    """ISS-FW-003: insiden is a DASHBOARD_PAGES member (Peninjau gets default read
    access to the board), so mutation actions need their own role check."""

    def setUp(self):
        self.tenant = Tenant.objects.create(name="Instansi A")
        self.project = Project.objects.create(tenant=self.tenant, name="Proyek A")
        self.viewer = get_user_model().objects.create(username="peninjau.insiden")
        AnalystProfile.objects.update_or_create(
            user=self.viewer,
            defaults={"tenant": self.tenant, "role": AnalystProfile.ROLE_VIEWER},
        )
        self.client.force_login(self.viewer)
        self.opd = OPD.objects.create(
            project=self.project, name="Dinas Pekerjaan Umum", slug="pu-viewer", abbr="PU"
        )
        self.incident = Incident.objects.create(
            project=self.project, title="Jalan Rusak", severity=Incident.SEVERITY_HIGH,
        )

    def test_viewer_can_view_board_and_detail(self):
        self.assertEqual(self.client.get(reverse("analytics:insiden")).status_code, 200)
        self.assertEqual(
            self.client.get(reverse("analytics:insiden_detail", args=[self.incident.pk])).status_code,
            200,
        )

    def test_viewer_cannot_promote_candidate(self):
        response = self.client.post(reverse("analytics:insiden_promote", args=[self.incident.pk]))
        self.assertEqual(response.status_code, 403)
        self.incident.refresh_from_db()
        self.assertFalse(self.incident.is_confirmed)

    def test_viewer_cannot_assign_opd(self):
        response = self.client.post(
            reverse("analytics:insiden_assign", args=[self.incident.pk]), {"opd": self.opd.pk},
        )
        self.assertEqual(response.status_code, 403)
        self.incident.refresh_from_db()
        self.assertIsNone(self.incident.assigned_opd)

    def test_viewer_cannot_change_status(self):
        response = self.client.post(
            reverse("analytics:insiden_status", args=[self.incident.pk]),
            {"status": Incident.STATUS_ASSIGNED},
        )
        self.assertEqual(response.status_code, 403)

    def test_viewer_cannot_add_note(self):
        response = self.client.post(
            reverse("analytics:insiden_note", args=[self.incident.pk]),
            {"description": "Catatan dari peninjau"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.incident.events.filter(description="Catatan dari peninjau").exists())

    def test_viewer_cannot_generate_response(self):
        response = self.client.post(
            reverse("analytics:insiden_response_generate", args=[self.incident.pk])
        )
        self.assertEqual(response.status_code, 403)

    def test_viewer_cannot_trigger_refresh(self):
        response = self.client.post(reverse("analytics:insiden_refresh"))
        self.assertEqual(response.status_code, 403)


class DemoSeedTest(TestCase):
    def setUp(self):
        # seed_kulon_progo_demo() reuses the shared platform/reference rows created
        # by seed_core(); apps/core/tests/test_kulon_progo_demo.py follows the same
        # pattern.
        from apps.core.seed import seed_core

        seed_core()

    def test_demo_seed_creates_opds_for_assignment(self):
        from apps.core import demo_kulon_progo

        demo_kulon_progo.seed_kulon_progo_demo()

        self.assertTrue(OPD.objects.filter(slug="pu").exists())
        self.assertTrue(OPD.objects.filter(slug="dlh").exists())

    def test_demo_seed_produces_a_board_an_operator_can_actually_triage(self):
        # The demo is how this feature gets evaluated. A seed that leaves the board
        # empty demonstrates nothing, so pin both that detection finds something and
        # that the results span severity tiers rather than landing all on one.
        from apps.analytics import incidents
        from apps.analytics.models import Incident
        from apps.core import demo_kulon_progo

        _tenant, project = demo_kulon_progo.seed_kulon_progo_demo()

        found = incidents.refresh_candidates(project)

        self.assertGreaterEqual(len(found), 3, "demo seed detects no incidents")
        severities = {incident.severity for incident in found}
        self.assertIn(Incident.SEVERITY_CRITICAL, severities)
        self.assertGreater(
            len(severities), 1, "every demo incident landed on the same severity"
        )

    def test_demo_seed_is_idempotent(self):
        from apps.core import demo_kulon_progo

        demo_kulon_progo.seed_kulon_progo_demo()
        demo_kulon_progo.seed_kulon_progo_demo()

        self.assertEqual(OPD.objects.filter(slug="pu").count(), 1)


class IncidentRefreshTriggerTest(TestCase):
    """Fix 1: detection must be reachable from the UI, not just the URL."""

    def setUp(self):
        self.tenant = Tenant.objects.create(name="Instansi A")
        self.project = Project.objects.create(tenant=self.tenant, name="Proyek A")
        user = get_user_model().objects.create_user(username="analis", password="rahasia123")
        AnalystProfile.objects.update_or_create(
            user=user,
            defaults={"tenant": self.tenant, "role": AnalystProfile.ROLE_ANALYST},
        )
        self.client.force_login(user)

        self.platform = Platform.objects.create(slug="x", display_name="X")
        self.province = Province.objects.create(name="DI Yogyakarta")
        self.regency = Regency.objects.create(province=self.province, name="Depok")
        cat = Category.objects.create(name="Infrastruktur")
        sub = SubCategory.objects.create(category=cat, name="Jalan")
        self.issue = Issue.objects.create(subcategory=sub, name="Jalan Rusak")
        for _ in range(8):
            mention = Mention.objects.create(
                project=self.project, platform=self.platform, regency=self.regency,
                author_handle="@warga", content_snippet="jalan berlubang",
                sentiment=Mention.SENTIMENT_NEGATIVE, emotion=Mention.EMOTION_ANGER,
                posted_at=timezone.now(),
            )
            IssueLabel.objects.create(
                mention=mention, issue=self.issue, source=IssueLabel.SOURCE_AUTO
            )

    def test_board_has_a_reachable_refresh_trigger(self):
        response = self.client.get(reverse("analytics:insiden"))
        self.assertContains(response, reverse("analytics:insiden_refresh"))

    def test_posting_to_refresh_creates_candidates_and_redirects(self):
        self.assertEqual(Incident.objects.filter(project=self.project).count(), 0)

        response = self.client.post(reverse("analytics:insiden_refresh"))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Incident.objects.filter(project=self.project).count(), 1)


class IncidentSignalLinkTest(TestCase):
    """The "Lihat →" link beside each escalation signal must carry the incident (#26).

    It used to render only ``?bukti=<kind>``, which opens every mention in the
    project rather than the mentions the signal measured.
    """

    def setUp(self):
        tenant = Tenant.objects.create(name="Instansi A")
        self.project = Project.objects.create(tenant=tenant, name="Proyek A")
        user = get_user_model().objects.create_user(username="analis", password="rahasia123")
        AnalystProfile.objects.update_or_create(
            user=user, defaults={"tenant": tenant, "role": AnalystProfile.ROLE_ANALYST},
        )
        self.client.force_login(user)
        platform = Platform.objects.create(slug="x", display_name="X")
        self.incident = Incident.objects.create(
            project=self.project, title="Jalan Rusak", severity=Incident.SEVERITY_LOW,
        )
        for hours in (1, 2, 3):
            self.incident.mentions.add(Mention.objects.create(
                project=self.project, platform=platform, author_handle="@warga",
                content_snippet="jalan berlubang", sentiment=Mention.SENTIMENT_NEGATIVE,
                posted_at=timezone.now() - timedelta(hours=hours),
            ))
        escalation.assess_incident(self.incident)

    def test_signal_links_carry_the_incident(self):
        response = self.client.get(
            reverse("analytics:insiden_detail", args=[self.incident.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, f"?bukti=mention&amp;incident={self.incident.pk}&amp;since="
        )
        self.assertNotContains(response, '?bukti=mention"')

    def _mention(self, project, handle, sentiment=Mention.SENTIMENT_NEUTRAL):
        return Mention.objects.create(
            project=project, platform=Platform.objects.get(slug="x"),
            author_handle=handle, content_snippet="jalan berlubang",
            sentiment=sentiment, posted_at=timezone.now() - timedelta(minutes=5),
        )

    def _link(self, response, kind):
        hrefs = re.findall(r'href="([^"]+)"', response.content.decode())
        return next(unescape(href) for href in hrefs if f"?bukti={kind}&" in href)

    def test_attribution_link_uses_the_incidents_project_and_attribution_sentiment(self):
        second = Project.objects.create(tenant=self.project.tenant, name="Proyek B")
        incident = Incident.objects.create(project=second, title="Insiden di proyek B")
        member = self._mention(second, "@neutral_member")
        wrong_project = self._mention(self.project, "@other_project")
        foreign = self._mention(
            Project.objects.create(tenant=Tenant.objects.create(name="Instansi B"), name="Lain"),
            "@foreign_member",
        )
        incident.mentions.add(member, wrong_project, foreign)
        target = AttributionTarget.objects.create(project=second, name="Dinas PU")
        for mention in (member, wrong_project, foreign):
            MentionAttribution.objects.create(
                mention=mention, target=target, sentiment=Mention.SENTIMENT_NEGATIVE,
            )
        detail = self.client.get(reverse("analytics:insiden_detail", args=[incident.pk]))
        feed = self.client.get(self._link(detail, "attribution"))
        self.assertEqual(feed.context["page_obj"].paginator.count, 1)
        self.assertContains(feed, "@neutral_member")
        for response in (detail, feed):
            self.assertNotContains(response, "@other_project")
            self.assertNotContains(response, "@foreign_member")
        self.assertEqual(detail.context["attribution"]["total"], 1)

        export_url = reverse("analytics:export_mentions")
        csv = self.client.get(f"{export_url}?{feed.context['export_query']}format=csv")
        text = b"".join(csv.streaming_content).decode()
        self.assertIn("@neutral_member", text)
        self.assertNotIn("@other_project", text)
        self.assertNotIn("@foreign_member", text)

        assessment = escalation.assess_incident(incident, window_days=1 / 24)
        velocity = next(signal for signal in assessment.signals if signal["key"] == "velocity")
        self.assertEqual(velocity["raw"], 1.0)

    def test_pagination_keeps_the_incident_scope(self):
        self.incident.mentions.add(*[
            self._mention(self.project, f"@member{i}") for i in range(25)
        ])
        self._mention(self.project, "@not_in_incident")
        escalation.assess_incident(self.incident)
        detail = self.client.get(reverse("analytics:insiden_detail", args=[self.incident.pk]))
        feed_url = self._link(detail, "mention")
        feed = self.client.get(feed_url)
        href = re.search(r'href="(\?page=2[^\"]*)"', feed.content.decode()).group(1)
        second_page = self.client.get(reverse("analytics:feed") + unescape(href))
        self.assertEqual(second_page.context["page_obj"].paginator.count, 28)
        self.assertNotContains(second_page, "@not_in_incident")
        self.assertContains(feed, 'type="hidden" name="incident"')

    def test_legacy_assessment_does_not_link_to_unscoped_evidence(self):
        assessment = self.incident.escalations.latest("computed_at")
        for signal in assessment.signals:
            signal["evidence_params"] = {}
        assessment.save(update_fields=["signals"])
        detail = self.client.get(reverse("analytics:insiden_detail", args=[self.incident.pk]))
        self.assertNotContains(detail, "Lihat periode ini")
        self.assertNotContains(detail, "Lihat percakapan")
        self.assertContains(detail, "Bukti belum tertaut")


class IncidentSupportingMentionsTest(TestCase):
    """PR-2 of #26: the detail page counts every mention behind the incident,
    not only the first twenty shown."""

    def setUp(self):
        tenant = Tenant.objects.create(name="Instansi A")
        self.project = Project.objects.create(tenant=tenant, name="Proyek A")
        user = get_user_model().objects.create_user(username="analis", password="rahasia123")
        AnalystProfile.objects.update_or_create(
            user=user, defaults={"tenant": tenant, "role": AnalystProfile.ROLE_ANALYST},
        )
        self.client.force_login(user)
        self.platform = Platform.objects.create(slug="x", display_name="X")
        self.incident = Incident.objects.create(
            project=self.project, title="Jalan Rusak", severity=Incident.SEVERITY_HIGH,
        )

    def _mention(self, handle):
        return Mention.objects.create(
            project=self.project, platform=self.platform, author_handle=handle,
            content_snippet="jalan berlubang", sentiment=Mention.SENTIMENT_NEGATIVE,
            posted_at=timezone.now(),
        )

    def test_count_reports_every_supporting_mention_not_only_the_first_twenty(self):
        self.incident.mentions.add(*[self._mention(f"@warga{i}") for i in range(25)])

        response = self.client.get(
            reverse("analytics:insiden_detail", args=[self.incident.pk])
        )

        self.assertContains(response, "Postingan terkait (25)")

    
    def test_note_says_how_many_counted_mentions_are_no_longer_available(self):
        incident = Incident.objects.create(
            project=self.project, title="Banjir", severity=Incident.SEVERITY_HIGH,
            mention_count=25,
        )
        incident.mentions.add(*[self._mention(f"@banjir{i}") for i in range(23)])

        response = self.client.get(
            reverse("analytics:insiden_detail", args=[incident.pk])
        )

        self.assertContains(response, "2 dari 25 sebutan tidak lagi tersedia.")

    def test_no_note_when_every_counted_mention_is_available(self):
        incident = Incident.objects.create(
            project=self.project, title="Banjir", severity=Incident.SEVERITY_HIGH,
            mention_count=3,
        )
        incident.mentions.add(*[self._mention(f"@banjir{i}") for i in range(3)])

        response = self.client.get(
            reverse("analytics:insiden_detail", args=[incident.pk])
        )

        self.assertContains(response, "Postingan terkait (3)")
        self.assertNotContains(response, "tidak lagi tersedia")

    def test_show_all_link_opens_the_incidents_own_mentions(self):
        self.incident.mentions.add(*[self._mention(f"@warga{i}") for i in range(25)])
        self._mention("@bukan_anggota")

        response = self.client.get(
            reverse("analytics:insiden_detail", args=[self.incident.pk])
        )

        feed_url = reverse("analytics:feed")
        self.assertContains(
            response,
            f'href="{feed_url}?bukti=mention&amp;incident={self.incident.pk}"',
        )
        self.assertContains(response, "Lihat semua 25 sebutan")
        feed = self.client.get(
            f"{feed_url}?bukti=mention&incident={self.incident.pk}"
        )
        self.assertEqual(feed.context["page_obj"].paginator.count, 25)


class IncidentEvidencePanelTest(TestCase):
    """Each mention listed on the incident page carries its evidence panel (#26)."""

    def setUp(self):
        tenant = Tenant.objects.create(name="Instansi A")
        self.project = Project.objects.create(tenant=tenant, name="Proyek A")
        user = get_user_model().objects.create_user(username="analis", password="rahasia123")
        AnalystProfile.objects.update_or_create(
            user=user, defaults={"tenant": tenant, "role": AnalystProfile.ROLE_ANALYST},
        )
        self.client.force_login(user)
        self.platform = Platform.objects.create(slug="x", display_name="X")
        province = Province.objects.create(name="DI Yogyakarta")
        self.regency = Regency.objects.create(province=province, name="Kulon Progo")
        self.target = AttributionTarget.objects.create(project=self.project, name="Dinas PU")
        self.incident = Incident.objects.create(
            project=self.project, title="Jalan Rusak", severity=Incident.SEVERITY_HIGH,
        )
        self.url = reverse("analytics:insiden_detail", args=[self.incident.pk])

    def _mention(self, handle, project=None):
        mention = Mention.objects.create(
            project=project or self.project, platform=self.platform,
            regency=self.regency, author_handle=handle,
            content_snippet="jalan berlubang", sentiment=Mention.SENTIMENT_NEGATIVE,
            posted_at=timezone.now(),
        )
        MentionRawPayload.objects.create(
            mention=mention, payload="{}", checksum="0" * 64, byte_size=2,
            captured_at=timezone.now(),
        )
        MentionAttribution.objects.create(
            mention=mention, target=self.target, sentiment=Mention.SENTIMENT_NEGATIVE,
        )
        return mention

    def test_every_listed_mention_has_an_evidence_panel(self):
        self.incident.mentions.add(*[self._mention(f"@warga{i}") for i in range(25)])

        response = self.client.get(self.url)

        self.assertContains(response, 'class="feed-provenance"', count=20)

    def test_list_says_how_many_of_the_total_it_shows(self):
        self.incident.mentions.add(*[self._mention(f"@warga{i}") for i in range(25)])

        response = self.client.get(self.url)

        self.assertContains(response, "Menampilkan 20 dari 25 sebutan")

    def test_panels_add_no_queries_per_mention(self):
        small = Incident.objects.create(
            project=self.project, title="Kecil", severity=Incident.SEVERITY_LOW,
        )
        large = Incident.objects.create(
            project=self.project, title="Besar", severity=Incident.SEVERITY_LOW,
        )
        small.mentions.add(*[self._mention(f"@kecil{i}") for i in range(2)])
        large.mentions.add(*[self._mention(f"@besar{i}") for i in range(20)])
        small_url = reverse("analytics:insiden_detail", args=[small.pk])
        large_url = reverse("analytics:insiden_detail", args=[large.pk])
        self.client.get(small_url)  # warm-up, so one-time queries are not counted

        with CaptureQueriesContext(connection) as small_ctx:
            self.client.get(small_url)
        with CaptureQueriesContext(connection) as large_ctx:
            self.client.get(large_url)

        self.assertEqual(len(small_ctx), len(large_ctx))

    def test_another_tenants_mention_never_appears_in_the_list(self):
        other = Project.objects.create(
            tenant=Tenant.objects.create(name="Instansi B"), name="Proyek B",
        )
        mine = self._mention("@milik_sendiri")
        foreign = self._mention("@milik_tetangga", project=other)
        self.incident.mentions.add(mine, foreign)

        response = self.client.get(self.url)

        self.assertContains(response, "@milik_sendiri")
        self.assertNotContains(response, "@milik_tetangga")
        self.assertContains(response, 'class="feed-provenance"', count=1)

    def test_detail_page_ships_the_copy_script_for_the_panels(self):
        self.incident.mentions.add(self._mention("@warga"))

        response = self.client.get(self.url)

        self.assertContains(response, "data-provenance-copy")
        self.assertContains(response, "navigator.clipboard")

    def test_feed_still_ships_the_copy_script(self):
        self._mention("@warga")

        response = self.client.get(reverse("analytics:feed"))

        self.assertContains(response, "navigator.clipboard")
        