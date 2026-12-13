"""Slice E: the guarantee that no KPI is a black box.

Every ``Metric`` this platform renders must be able to show its work — the method
that produced it, and the exact mentions behind it. These tests walk the real
selectors over a realistic corpus and fail the build if any metric cannot.

That is the point of the whole evidence spine: "avoid black-box analytics" is a
property enforced here, not a claim made in a slide.
"""
from django.http import QueryDict
from django.test import TestCase
from django.utils import timezone

from apps.core.models import Platform, Project, Province, Regency, Tenant
from apps.analytics import (
    attribution, comment_intel, drivers, escalation, incidents, selectors,
)
from apps.analytics.metrics import (
    LOW_CONFIDENCE, EvidenceRef, Metric, RESOLVERS, resolve_evidence,
)
from apps.analytics.models import (
    AttributionTarget, Category, Incident, Issue, IssueLabel, Mention,
    MentionAttribution, OPD, SubCategory,
)


def walk_metrics(node, path="root"):
    """Yield every Metric reachable in a selector's return value."""
    if isinstance(node, Metric):
        yield path, node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from walk_metrics(value, f"{path}.{key}")
    elif isinstance(node, (list, tuple)):
        for index, value in enumerate(node):
            yield from walk_metrics(value, f"{path}[{index}]")


class ConformanceTest(TestCase):
    """A corpus rich enough that every screen produces real metrics."""

    def setUp(self):
        self.tenant = Tenant.objects.create(name="Pemkab Kulon Progo")
        self.project = Project.objects.create(tenant=self.tenant, name="Pemantauan")
        self.x = Platform.objects.create(
            slug="x", display_name="X (Twitter)", method=Platform.METHOD_INTERNAL
        )
        self.fb = Platform.objects.create(
            slug="fb", display_name="Facebook", method=Platform.METHOD_INTERNAL
        )
        province = Province.objects.create(name="DI Yogyakarta")
        self.regency = Regency.objects.create(province=province, name="Kulon Progo")
        self.opd = OPD.objects.create(
            project=self.project, name="Dinas Pekerjaan Umum", slug="pu", abbr="PU"
        )

        attribution.ensure_registry(self.project)
        drivers.ensure_drivers(self.project)
        self.own = AttributionTarget.objects.get(
            project=self.project, level=AttributionTarget.LEVEL_KABUPATEN
        )
        self.pusat = AttributionTarget.objects.get(
            project=self.project, level=AttributionTarget.LEVEL_PUSAT
        )
        self.pu_target = AttributionTarget.objects.get(name="Dinas Pekerjaan Umum")

        self.now = timezone.now()
        self.incident = Incident.objects.create(
            project=self.project, title="Jalan Rusak", regency=self.regency,
        )
        self._build_corpus()

    def _mention(self, text, sentiment, platform=None, hours=1, handle="@warga",
                 content_type=Mention.CONTENT_POST, parent=None):
        return Mention.objects.create(
            project=self.project, platform=platform or self.x, author_handle=handle,
            content_snippet=text, sentiment=sentiment, emotion=Mention.EMOTION_ANGER,
            posted_at=self.now - timezone.timedelta(hours=hours),
            engagement_count=25, regency=self.regency,
            content_type=content_type, parent=parent,
        )

    def _build_corpus(self):
        targets = [self.pusat, self.own, self.pu_target]
        for index in range(12):
            mention = self._mention(
                "jalan berlubang dibiarkan bertahun tahun",
                Mention.SENTIMENT_NEGATIVE,
                platform=self.x if index % 2 else self.fb,
                handle=f"@warga{index}",
                hours=index + 1,
            )
            MentionAttribution.objects.create(
                mention=mention, target=targets[index % 3],
                sentiment=Mention.SENTIMENT_NEGATIVE, confidence=0.85,
            )
            drivers.label(mention)
            self.incident.mentions.add(mention)

        root = self._mention(
            "pemkab resmikan ruas jalan baru", Mention.SENTIMENT_NEUTRAL,
            handle="@humas", hours=20,
        )
        MentionAttribution.objects.create(
            mention=root, target=self.own,
            sentiment=Mention.SENTIMENT_NEUTRAL, confidence=0.7,
        )
        for index in range(8):
            comment = self._mention(
                "bohong, jalan lain masih rusak parah" if index else "dasar bangsat goblok",
                Mention.SENTIMENT_NEGATIVE, handle=f"@komentator{index}",
                hours=19, content_type=Mention.CONTENT_COMMENT, parent=root,
            )
            comment_intel.enrich(comment)
        comment_intel.recompute_thread(root)
        escalation.assess_incident(self.incident)

    def _all_metrics(self):
        sources = {
            "ringkasan.attribution": selectors.attribution_summary(self.project),
            "ringkasan.drivers": selectors.driver_summary(self.project),
            "ringkasan.threads": selectors.thread_summary(self.project),
            "insiden.attribution": selectors.incident_attribution(self.incident),
        }
        found = []
        for name, payload in sources.items():
            found.extend(walk_metrics(payload, name))
        return found

    def test_the_corpus_actually_produces_metrics(self):
        """Guards the tests below: a conformance suite that walks nothing passes
        vacuously, which would be worse than having no suite at all."""
        metrics = self._all_metrics()
        self.assertGreaterEqual(len(metrics), 8)

    def test_every_metric_declares_how_it_was_computed(self):
        for path, metric in self._all_metrics():
            with self.subTest(metric=path):
                self.assertTrue(metric.method.strip(), f"{path} has no method")
                self.assertTrue(metric.label.strip(), f"{path} has no label")

    def test_every_metric_with_contributing_rows_has_resolvable_evidence(self):
        for path, metric in self._all_metrics():
            if not metric.contributing:
                continue
            with self.subTest(metric=path):
                self.assertIsNotNone(
                    metric.evidence, f"{path} counts rows but offers no evidence"
                )
                resolved = resolve_evidence(self.project, metric.evidence).count()
                self.assertGreater(
                    resolved, 0, f"{path} resolves to no supporting mentions"
                )

    def test_contributing_count_matches_the_evidence_it_links_to(self):
        """The bug class this catches: a displayed number and its drill-down
        quietly diverging, so a reader who checks finds different data."""
        for path, metric in self._all_metrics():
            if not metric.contributing:
                continue
            with self.subTest(metric=path):
                resolved = resolve_evidence(self.project, metric.evidence).count()
                self.assertEqual(
                    resolved, metric.contributing,
                    f"{path} claims {metric.contributing} rows but resolves {resolved}",
                )

    def test_every_metric_evidence_kind_is_registered(self):
        for path, metric in self._all_metrics():
            if metric.evidence is None:
                continue
            with self.subTest(metric=path):
                self.assertIn(metric.evidence.kind, RESOLVERS)

    def test_evidence_params_survive_a_querystring_round_trip(self):
        from apps.analytics.metrics import EvidenceRef

        for path, metric in self._all_metrics():
            if metric.evidence is None:
                continue
            with self.subTest(metric=path):
                params = dict(
                    pair.split("=", 1)
                    for pair in metric.evidence.to_query().split("&")
                )
                rebuilt = EvidenceRef.from_params(params)
                self.assertIsNotNone(rebuilt, f"{path} evidence does not round trip")
                self.assertEqual(rebuilt.kind, metric.evidence.kind)

    def test_confidence_is_reported_within_range(self):
        for path, metric in self._all_metrics():
            with self.subTest(metric=path):
                self.assertGreaterEqual(metric.confidence, 0.0)
                self.assertLessEqual(metric.confidence, 1.0)
                self.assertGreaterEqual(metric.low_confidence_pct, 0)
                self.assertLessEqual(metric.low_confidence_pct, 100)

    def test_confidence_band_is_never_silently_blank(self):
        for path, metric in self._all_metrics():
            with self.subTest(metric=path):
                self.assertIn(
                    metric.confidence_band,
                    {"tinggi", "sedang", "rendah", "tidak tersedia"},
                )

    def test_low_confidence_rows_are_counted_not_hidden(self):
        """Suppressing weak labels would misrepresent confidence itself, so a
        low-confidence attribution must still appear in both count and evidence."""
        weak = self._mention(
            "entah siapa yang salah", Mention.SENTIMENT_NEGATIVE, handle="@ragu"
        )
        MentionAttribution.objects.create(
            mention=weak, target=self.pusat,
            sentiment=Mention.SENTIMENT_NEGATIVE, confidence=LOW_CONFIDENCE - 0.2,
        )
        summary = selectors.attribution_summary(self.project)
        pusat_level = next(
            level for level in summary["levels"]
            if level["level"] == AttributionTarget.LEVEL_PUSAT
        )
        metric = pusat_level["metric"]
        self.assertGreater(metric.low_confidence_pct, 0)
        self.assertEqual(
            resolve_evidence(self.project, metric.evidence).count(),
            metric.contributing,
        )


class EscalationEvidenceTest(ConformanceTest):
    def test_every_available_escalation_signal_shows_its_working(self):
        assessment = escalation.latest_for(self.incident)
        self.assertIsNotNone(assessment)
        for signal in assessment.signals:
            with self.subTest(signal=signal["key"]):
                self.assertIn("weight", signal)
                self.assertIn("contribution", signal)
                self.assertTrue(signal["label"])
                if signal["available"]:
                    self.assertTrue(
                        signal["note"], f"{signal['key']} fired without explaining itself"
                    )

    def test_unavailable_signals_are_named_rather_than_scored_as_zero(self):
        assessment = escalation.latest_for(self.incident)
        for signal in assessment.signals:
            if not signal["available"]:
                self.assertEqual(signal["contribution"], 0)
                self.assertIn(signal["label"], assessment.why)

    def test_signal_evidence_kinds_are_registered(self):
        assessment = escalation.latest_for(self.incident)
        for signal in assessment.signals:
            if signal["evidence_kind"]:
                self.assertIn(signal["evidence_kind"], RESOLVERS)


class RingkasanEvidenceWindowTest(TestCase):
    """Ringkasan counts only non-political mentions from the last 30 days, so the
    "Lihat sebutan pendukung" link must open exactly those mentions (#40).

    The reference is resolved through a querystring, as the feed does: a filter
    the resolver does not register is dropped by ``EvidenceRef.from_params``, and
    resolving the in-memory reference directly would not notice.
    """

    COUNTED = 3

    def setUp(self):
        tenant = Tenant.objects.create(name="Pemkab Kulon Progo")
        self.project = Project.objects.create(tenant=tenant, name="Pemantauan")
        platform = Platform.objects.create(
            slug="x", display_name="X (Twitter)", method=Platform.METHOD_INTERNAL
        )
        OPD.objects.create(
            project=self.project, name="Dinas Pekerjaan Umum", slug="pu", abbr="PU"
        )
        attribution.ensure_registry(self.project)
        drivers.ensure_drivers(self.project)
        target = AttributionTarget.objects.get(
            project=self.project, name="Dinas Pekerjaan Umum"
        )

        now = timezone.now()
        counted = [(now - timezone.timedelta(hours=h + 1), False) for h in range(self.COUNTED)]
        left_out = [
            (now - timezone.timedelta(days=45), False),  # older than the window
            (now - timezone.timedelta(days=46), False),
            (now - timezone.timedelta(hours=2), True),   # political
            (now - timezone.timedelta(hours=3), True),
        ]
        for index, (posted_at, political) in enumerate(counted + left_out):
            mention = Mention.objects.create(
                project=self.project, platform=platform,
                author_handle=f"@warga{index}",
                content_snippet="jalan berlubang dibiarkan bertahun tahun",
                sentiment=Mention.SENTIMENT_NEGATIVE, posted_at=posted_at,
                is_political=political,
            )
            MentionAttribution.objects.create(
                mention=mention, target=target,
                sentiment=Mention.SENTIMENT_NEGATIVE, confidence=0.85,
            )
            drivers.label(mention)

    def _metrics(self):
        yield from walk_metrics(selectors.attribution_summary(self.project), "attribution")
        yield from walk_metrics(selectors.driver_summary(self.project), "drivers")

    def test_ringkasan_counts_only_recent_non_political_mentions(self):
        """Guards the test below: without a number to check the link against, the
        comparison would pass vacuously."""
        counts = [metric.contributing for _, metric in self._metrics() if metric.contributing]
        self.assertTrue(counts)
        self.assertEqual(set(counts), {self.COUNTED})

    def test_evidence_link_opens_exactly_the_mentions_behind_the_number(self):
        for path, metric in self._metrics():
            if not metric.contributing:
                continue
            with self.subTest(metric=path):
                ref = EvidenceRef.from_params(QueryDict(metric.evidence.to_query()))
                resolved = resolve_evidence(self.project, ref).count()
                self.assertEqual(
                    resolved, metric.contributing,
                    f"{path} shows {metric.contributing} but its link opens {resolved}",
                )

    def test_an_unreadable_since_opens_no_mentions_rather_than_all(self):
        ref = EvidenceRef.from_params(QueryDict("bukti=driver&since=bukan-tanggal"))
        self.assertEqual(resolve_evidence(self.project, ref).count(), 0)


class IncidentEvidenceTest(TestCase):
    """Every number on the Insiden page must link to the mentions behind it (#26).

    An incident counts the set `refresh_candidates` stored in `incident.mentions`.
    Its attribution links and its escalation-signal links used to resolve over the
    whole project instead, so they opened mentions the incident never counted.
    """

    def setUp(self):
        tenant = Tenant.objects.create(name="Pemkab Kulon Progo")
        self.project = Project.objects.create(tenant=tenant, name="Pemantauan")
        self.platform = Platform.objects.create(
            slug="x", display_name="X (Twitter)", method=Platform.METHOD_INTERNAL
        )
        province = Province.objects.create(name="DI Yogyakarta")
        self.regency = Regency.objects.create(province=province, name="Kulon Progo")
        OPD.objects.create(
            project=self.project, name="Dinas Pekerjaan Umum", slug="pu", abbr="PU"
        )
        attribution.ensure_registry(self.project)
        self.pu = AttributionTarget.objects.get(
            project=self.project, name="Dinas Pekerjaan Umum"
        )
        self.pusat = AttributionTarget.objects.get(
            project=self.project, level=AttributionTarget.LEVEL_PUSAT
        )
        sub = SubCategory.objects.create(
            category=Category.objects.create(name="Infrastruktur"), name="Jalan"
        )
        self.issue = Issue.objects.create(subcategory=sub, name="Jalan Rusak")

        # Five labelled negative mentions: enough for detection to raise an incident.
        members = [self._mention(hours=h + 1, labelled=True) for h in range(5)]
        for mention in members[:3]:
            self._blame(mention, self.pu, Mention.SENTIMENT_NEGATIVE)
        # One post that praises PU but blames the central government. Its negative
        # attribution is not to PU, so it is not part of PU's number.
        self._blame(members[3], self.pu, Mention.SENTIMENT_POSITIVE)
        self._blame(members[3], self.pusat, Mention.SENTIMENT_NEGATIVE)
        # Blames PU too, but carries no issue label, so it is not in the incident.
        self.outside = self._mention(hours=1, labelled=False)
        self._blame(self.outside, self.pu, Mention.SENTIMENT_NEGATIVE)

        self.incident = incidents.refresh_candidates(self.project)[0]

    def _mention(self, hours, labelled):
        mention = Mention.objects.create(
            project=self.project, platform=self.platform, regency=self.regency,
            author_handle="@warga", content_snippet="jalan berlubang",
            sentiment=Mention.SENTIMENT_NEGATIVE, engagement_count=10,
            posted_at=timezone.now() - timezone.timedelta(hours=hours),
        )
        if labelled:
            IssueLabel.objects.create(
                mention=mention, issue=self.issue, source=IssueLabel.SOURCE_AUTO
            )
        return mention

    def _blame(self, mention, target, sentiment):
        MentionAttribution.objects.create(
            mention=mention, target=target, sentiment=sentiment, confidence=0.85
        )

    def _open(self, query):
        """Resolve a link the way the feed does, from its querystring."""
        ref = EvidenceRef.from_params(QueryDict(query))
        return set(resolve_evidence(self.project, ref).values_list("pk", flat=True))

    def test_supporting_mentions_are_the_set_the_count_was_taken_from(self):
        supporting = incidents.supporting_mentions(self.incident)
        self.assertEqual(self.incident.mention_count, 5)
        self.assertEqual(supporting.count(), self.incident.mention_count)
        self.assertNotIn(self.outside, supporting)

    def test_a_mention_from_another_tenant_never_supports_an_incident(self):
        other = Project.objects.create(
            tenant=Tenant.objects.create(name="Kemenko PMK"), name="Pangan"
        )
        foreign = Mention.objects.create(
            project=other, platform=self.platform, author_handle="@lain",
            content_snippet="jalan berlubang", sentiment=Mention.SENTIMENT_NEGATIVE,
            posted_at=timezone.now(),
        )
        self.incident.mentions.add(foreign)

        supporting = incidents.supporting_mentions(self.incident)
        self.assertNotIn(foreign, supporting)
        self.assertEqual(supporting.count(), 5)

    def test_attribution_links_open_exactly_the_counted_mentions(self):
        targets = selectors.incident_attribution(self.incident)["targets"]
        self.assertTrue(targets)
        for entry in targets:
            metric = entry["metric"]
            with self.subTest(target=entry["name"]):
                opened = len(self._open(metric.evidence.to_query()))
                self.assertEqual(
                    opened, metric.contributing,
                    f"{entry['name']} shows {metric.contributing} but its link opens {opened}",
                )

    def test_every_signal_link_opens_only_this_incident_inside_its_window(self):
        from apps.analytics.templatetags.analytics_extras import evidence_query

        # Kept by an earlier detection, but older than the assessment window.
        old = self._mention(hours=24 * 10, labelled=True)
        self.incident.mentions.add(old)
        assessment = escalation.assess_incident(self.incident)
        assessment.refresh_from_db()  # read the signals back as stored JSON
        in_window = set(
            incidents.supporting_mentions(self.incident)
            .filter(
                posted_at__gte=assessment.window_start,
                posted_at__lte=assessment.window_end,
            )
            .values_list("pk", flat=True)
        )

        linked = [s for s in assessment.signals if s["evidence_kind"]]
        self.assertTrue(linked)
        for signal in linked:
            with self.subTest(signal=signal["key"]):
                opened = self._open(evidence_query(signal))
                self.assertTrue(opened)
                self.assertLessEqual(opened, in_window)
                if signal["key"] == "velocity":
                    self.assertEqual(opened, in_window)

    def test_an_incident_link_opened_in_another_tenant_opens_nothing(self):
        other = Project.objects.create(
            tenant=Tenant.objects.create(name="Kemenko PMK"), name="Pangan"
        )
        ref = EvidenceRef("mention", {"incident": self.incident.pk})
        self.assertEqual(resolve_evidence(other, ref).count(), 0)
        self.assertEqual(resolve_evidence(self.project, ref).count(), 5)

    def test_an_unreadable_incident_id_opens_no_mentions(self):
        self.assertEqual(self._open("bukti=mention&incident=bukan-angka"), set())
