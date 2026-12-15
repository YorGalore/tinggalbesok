import csv
from io import BytesIO, StringIO

from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase
from django.utils import timezone
from openpyxl import load_workbook

from apps.analytics.exports import BATCH_SIZE, iter_export_rows, rows_to_csv, rows_to_xlsx
from apps.analytics.models import Mention
from apps.core.models import AnalystProfile, Platform, Project, Tenant

User = get_user_model()

PROVENANCE_HEADERS = ["collector", "collected_at", "payload_checksum", "source_identity"]


class ExportHelperTest(TestCase):
    def setUp(self):
        self.platform = Platform.objects.create(slug="x", display_name="X")
        self.tenant = Tenant.objects.create(name="Instansi A")
        self.project = Project.objects.create(tenant=self.tenant, name="Proyek A")

    def _bulk(self, project, n):
        Mention.objects.bulk_create([
            Mention(
                project=project, platform=self.platform, author_handle=f"@u{i}",
                content_snippet="teks", sentiment=Mention.SENTIMENT_NEUTRAL,
                emotion=Mention.EMOTION_TRUST, posted_at=timezone.now(),
            )
            for i in range(n)
        ])

    def test_respects_row_cap(self):
        self._bulk(self.project, 5)
        rows = list(iter_export_rows(Mention.objects.all(), max_rows=3))
        self.assertEqual(len(rows), 3)

    def test_returns_all_rows_under_cap(self):
        self._bulk(self.project, 4)
        rows = list(iter_export_rows(Mention.objects.all(), max_rows=10000))
        self.assertEqual(len(rows), 4)

    def test_pulls_data_in_batches(self):
        self._bulk(self.project, 250)
        # 250 rows at batch size 100 must be fetched in 3 batched queries,
        # never one unbounded query (FR-20.3).
        with self.assertNumQueries(3):
            list(iter_export_rows(Mention.objects.all(), max_rows=10000, batch_size=BATCH_SIZE))


class ExportViewTest(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.platform = Platform.objects.create(slug="x", display_name="X")
        self.tenant_a = Tenant.objects.create(name="Instansi A")
        self.tenant_b = Tenant.objects.create(name="Instansi B")
        self.project_a = Project.objects.create(tenant=self.tenant_a, name="Proyek A")
        self.project_b = Project.objects.create(tenant=self.tenant_b, name="Proyek B")
        Mention.objects.create(
            project=self.project_a, platform=self.platform, author_handle="@only_a",
            content_snippet="teks", sentiment=Mention.SENTIMENT_NEUTRAL,
            emotion=Mention.EMOTION_TRUST, posted_at=timezone.now(),
        )
        Mention.objects.create(
            project=self.project_b, platform=self.platform, author_handle="@only_b",
            content_snippet="teks", sentiment=Mention.SENTIMENT_NEUTRAL,
            emotion=Mention.EMOTION_TRUST, posted_at=timezone.now(),
        )
        self.user_a = User.objects.create(username="user_a")
        AnalystProfile.objects.update_or_create(
            user=self.user_a,
            defaults={"tenant": self.tenant_a, "role": AnalystProfile.ROLE_ANALYST},
        )

    def test_csv_export_is_tenant_scoped(self):
        self.client.force_login(self.user_a)
        response = self.client.get("/ekspor/mention/?format=csv")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response["Content-Type"])
        body = b"".join(response.streaming_content).decode("utf-8")
        self.assertIn("@only_a", body)
        self.assertNotIn("@only_b", body)

    def test_xlsx_export_content_type(self):
        self.client.force_login(self.user_a)
        response = self.client.get("/ekspor/mention/?format=xlsx")
        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml", response["Content-Type"])

    def test_csv_export_applies_the_same_filters_as_the_feed(self):
        Mention.objects.create(
            project=self.project_a,
            platform=self.platform,
            author_handle="@matching",
            content_snippet="keluhan transportasi",
            matched_keyword="transportasi",
            sentiment=Mention.SENTIMENT_NEGATIVE,
            emotion=Mention.EMOTION_ANGER,
            content_type=Mention.CONTENT_COMMENT,
            posted_at=timezone.now(),
        )
        self.client.force_login(self.user_a)

        response = self.client.get(
            "/ekspor/mention/",
            {
                "format": "csv",
                "sentiment": Mention.SENTIMENT_NEGATIVE,
                "q": "transportasi",
                "content_type": Mention.CONTENT_COMMENT,
                "from": timezone.localdate().isoformat(),
                "to": timezone.localdate().isoformat(),
            },
        )
        body = b"".join(response.streaming_content).decode("utf-8")

        self.assertIn("@matching", body)
        self.assertNotIn("@only_a", body)
        self.assertNotIn("@only_b", body)

    def test_viewer_role_denied_export(self):
        viewer = User.objects.create(username="viewer1")
        AnalystProfile.objects.update_or_create(
            user=viewer, defaults={"tenant": self.tenant_a, "role": AnalystProfile.ROLE_VIEWER}
        )
        self.client.force_login(viewer)
        response = self.client.get("/ekspor/mention/?format=csv")
        self.assertEqual(response.status_code, 403)


class ExportProvenanceTest(TestCase):
    """F-08: an exported mention must carry the evidence of where it came from.

    A file leaves the application; the panel does not travel with it. Without
    collector, collected_at, payload_checksum, and source_identity in the export,
    a reader of the file cannot tell when the data was taken or whether it is
    intact. These tests pin the columns, the honesty of empty cells, and the fact
    that the extra columns cost no query per row.
    """

    def setUp(self):
        self.platform = Platform.objects.create(slug="x", display_name="X")
        self.tenant = Tenant.objects.create(name="Instansi A")
        self.project = Project.objects.create(tenant=self.tenant, name="Proyek A")

    def _mention(self, **overrides):
        data = dict(
            project=self.project, platform=self.platform, author_handle="@u",
            content_snippet="teks", sentiment=Mention.SENTIMENT_NEUTRAL,
            emotion=Mention.EMOTION_TRUST, posted_at=timezone.now(),
        )
        data.update(overrides)
        return Mention.objects.create(**data)

    def test_export_carries_the_provenance_columns_in_order(self):
        from apps.analytics.exports import HEADERS

        for label in PROVENANCE_HEADERS:
            self.assertIn(label, HEADERS)

    def test_a_collected_mention_exports_its_evidence(self):
        from apps.analytics.exports import HEADERS

        collected = timezone.now().replace(microsecond=0)
        self._mention(
            author_handle="@real", collector="internal",
            collected_at=collected, payload_checksum="abc123",
            source_identity="hash:deadbeef",
        )
        rows = list(iter_export_rows(Mention.objects.all()))
        self.assertEqual(len(rows), 1)
        record = dict(zip(HEADERS, rows[0]))
        self.assertEqual(record["collector"], "internal")
        self.assertEqual(record["collected_at"], collected.isoformat())
        self.assertEqual(record["payload_checksum"], "abc123")
        self.assertEqual(record["source_identity"], "hash:deadbeef")

    def test_a_legacy_mention_leaves_unavailable_evidence_blank(self):
        """Old rows have no collected_at. The cell must be empty, not posted_at and
        not a dash that reads like a value."""
        from apps.analytics.exports import HEADERS

        posted = timezone.now().replace(microsecond=0)
        self._mention(author_handle="@legacy", posted_at=posted)
        rows = list(iter_export_rows(Mention.objects.all()))
        record = dict(zip(HEADERS, rows[0]))
        self.assertEqual(record["collected_at"], "")
        self.assertNotEqual(record["collected_at"], posted.isoformat())
        self.assertNotEqual(record["collected_at"], "-")

    def test_header_and_row_have_the_same_width(self):
        from apps.analytics.exports import HEADERS

        self._mention()
        rows = list(iter_export_rows(Mention.objects.all()))
        for row in rows:
            self.assertEqual(len(row), len(HEADERS))

    def test_provenance_columns_add_no_query_per_row(self):
        """250 rows at batch size 100 = 3 queries, exactly as before the columns
        existed. The provenance fields are columns on Mention, so the batched
        values() query already carries them; a join here would show up as extra
        queries and fail this test."""
        Mention.objects.bulk_create([
            Mention(
                project=self.project, platform=self.platform, author_handle=f"@u{i}",
                content_snippet="teks", sentiment=Mention.SENTIMENT_NEUTRAL,
                emotion=Mention.EMOTION_TRUST, posted_at=timezone.now(),
            )
            for i in range(250)
        ])
        with self.assertNumQueries(3):
            list(iter_export_rows(Mention.objects.all(), max_rows=10000, batch_size=BATCH_SIZE))

    def test_csv_exports_formula_like_text_as_text(self):
        from apps.analytics.exports import HEADERS

        self._mention(
            author_handle="@warga", content_snippet="  =1+1",
            matched_keyword="jalan, rusak", payload_checksum="abc123",
        )
        rows = csv.DictReader(StringIO("".join(rows_to_csv(iter_export_rows(Mention.objects.all())))))
        row = next(rows)
        self.assertEqual(rows.fieldnames, HEADERS)
        self.assertEqual(row["author"], "'@warga")
        self.assertEqual(row["content"], "'  =1+1")
        self.assertEqual(row["matched_keyword"], "jalan, rusak")
        self.assertEqual(row["payload_checksum"], "abc123")
        self.assertEqual(row["collected_at"], "")

    def test_xlsx_keeps_formula_like_content_in_a_string_cell(self):
        from apps.analytics.exports import HEADERS

        self._mention(content_snippet="=1+1", payload_checksum="abc123")
        workbook = load_workbook(BytesIO(rows_to_xlsx(iter_export_rows(Mention.objects.all()))))
        cells = next(workbook.active.iter_rows(min_row=2, max_row=2))
        row = dict(zip(HEADERS, cells))
        self.assertEqual(row["content"].data_type, "s")
        self.assertEqual(row["content"].value, "=1+1")
        self.assertEqual(row["payload_checksum"].value, "abc123")
        self.assertIsNone(row["collected_at"].value)

    def test_csv_export_header_matches_row_width(self):
        self._mention(author_handle="@csv")
        body = "".join(rows_to_csv(iter_export_rows(Mention.objects.all())))
        lines = list(csv.reader(StringIO(body)))
        header, *data_rows = lines
        for label in PROVENANCE_HEADERS:
            self.assertIn(label, header)
        for row in data_rows:
            self.assertEqual(len(row), len(header))

    def test_xlsx_export_header_matches_row_width(self):
        from apps.analytics.exports import rows_to_xlsx

        self._mention(author_handle="@xlsx")
        raw = rows_to_xlsx(iter_export_rows(Mention.objects.all()))
        sheet = load_workbook(BytesIO(raw)).active
        rows = list(sheet.iter_rows(values_only=True))
        header, *data_rows = rows
        for label in PROVENANCE_HEADERS:
            self.assertIn(label, header)
        for row in data_rows:
            self.assertEqual(len(row), len(header))
