"""Repeated collection of the same article must produce one row, not one per scan.

This file exists because of a real duplicate found in the database on 21 October 2026:
the same kominfo Kulon Progo article appeared twice, with identical URL, identical
snippet, and different `posted_at` values 32 minutes apart.

The cause was not in the deduplication code. It was upstream: when a source stated no
publication date, the parser substituted `timezone.now()`. Since `source_identity` hashes
`posted_at`, every scan produced a fresh identity for the same article, so
`get_or_create` saw a new mention each time. Deduplication was working perfectly on a
value that changed by itself.

These tests pin the invariant that matters: **the identity of a mention must not depend
on when it was collected.** They are written against the public entry points rather
than the parsers, because the parser is where the mistake was made and the ingest path
is where the consequence appeared.
"""

from unittest import mock

from django.test import TestCase

from apps.analytics.identity import source_identity_for
from apps.analytics.models import Mention
from apps.core.models import Platform, Project, Tenant
from apps.governance import portal_crawler, scraping
from apps.governance.models import MonitoringKeyword, MonitoredDomain


FEED_WITHOUT_DATES = b"""<?xml version="1.0"?>
<rss version="2.0"><channel>
  <title>Portal Uji</title>
  <item>
    <title>Bupati Kulon Progo tinjau pasar rakyat</title>
    <link>https://uji.portal/berita/pasar</link>
    <description>Harga sembako stabil menurut warga.</description>
  </item>
  <item>
    <title>Program pangan desa Kulon Progo diluncurkan</title>
    <link>https://uji.portal/berita/pangan</link>
    <description>Warga Kulon Progo menyambut program pangan desa.</description>
  </item>
</channel></rss>"""

FEED_WITH_DATES = b"""<?xml version="1.0"?>
<rss version="2.0"><channel>
  <item>
    <title>Bupati Kulon Progo tinjau pasar rakyat</title>
    <link>https://uji.portal/berita/pasar</link>
    <description>Harga sembako stabil menurut warga.</description>
    <pubDate>Mon, 20 Oct 2026 08:00:00 +0700</pubDate>
  </item>
</channel></rss>"""


class ParserReturnsNoneForMissingDateTest(TestCase):
    """The parser must not invent a date. This is the root cause."""

    def test_feed_item_without_pubdate_has_no_posted_at(self):
        items = scraping.fetch_feed.__wrapped__ if False else None  # noqa: F841
        with mock.patch.object(scraping, "_http_get", return_value=FEED_WITHOUT_DATES):
            items = scraping.fetch_feed("https://uji.portal/feed/")

        self.assertEqual(len(items), 2)
        for item in items:
            self.assertIsNone(
                item["posted_at"],
                "tanggal karangan membuat identitas berubah setiap pemindaian",
            )

    def test_feed_item_with_pubdate_keeps_it(self):
        """The fix must not throw away a date the source actually provided."""
        with mock.patch.object(scraping, "_http_get", return_value=FEED_WITH_DATES):
            items = scraping.fetch_feed("https://uji.portal/feed/")

        self.assertEqual(len(items), 1)
        self.assertIsNotNone(items[0]["posted_at"])
        self.assertEqual(items[0]["posted_at"].year, 2026)


class RepeatedScanDeduplicatesTest(TestCase):
    """The consequence: scanning the same feed twice must not double the corpus."""

    def setUp(self):
        self.platform = Platform.objects.create(
            slug="berita", display_name="Berita", method=Platform.METHOD_INTERNAL
        )
        self.tenant = Tenant.objects.create(name="Pemkab Uji")
        self.project = Project.objects.create(tenant=self.tenant, name="Uji Dedup")
        self.domain = MonitoredDomain.objects.create(
            project=self.project,
            domain="uji.portal",
            adapter="RSS",
            status=MonitoredDomain.STATUS_ACTIVE,
            feed_url="https://uji.portal/feed/",
        )
        self.keyword = MonitoringKeyword.objects.create(
            project=self.project, keyword="Kulon Progo", is_active=True
        )

    def _scan(self):
        return scraping.run_scan(
            project=self.project,
            platform=self.platform,
            domains=[self.domain],
            keywords=[self.keyword],
        )

    def test_scanning_an_undated_feed_twice_creates_one_row_per_article(self):
        """The regression that was found in production data.

        Two scans of a feed whose items carry no `<pubDate>` must leave one row per
        article. Before the fix this produced two, because each scan hashed a different
        `timezone.now()` into the identity.
        """
        with mock.patch.object(scraping, "_http_get", return_value=FEED_WITHOUT_DATES):
            first = self._scan()
            second = self._scan()

        self.assertEqual(first["new_mentions"], 2)
        self.assertEqual(second["new_mentions"], 0, "pemindaian kedua membuat duplikat")
        self.assertEqual(Mention.objects.filter(project=self.project).count(), 2)

    def test_scanning_a_dated_feed_twice_creates_one_row_per_article(self):
        """The same guarantee for feeds that do state a date."""
        with mock.patch.object(scraping, "_http_get", return_value=FEED_WITH_DATES):
            first = self._scan()
            second = self._scan()

        self.assertEqual(first["new_mentions"], 1)
        self.assertEqual(second["new_mentions"], 0)
        self.assertEqual(Mention.objects.filter(project=self.project).count(), 1)

    def test_article_recovery_keeps_the_original_mention_and_payload(self):
        self.domain.adapter = "portal-rss"
        url = "https://uji.portal/berita/pasar"
        spec = portal_crawler.PortalSpec(
            "rss", self.domain.feed_url, ("https://uji.portal/berita/",)
        )
        feed = (FEED_WITH_DATES, "application/rss+xml", self.domain.feed_url)
        article = (
            b"<article><h1>Bupati Kulon Progo tinjau pasar rakyat</h1>"
            b"<p>Artikel lengkap tentang harga sembako di pasar.</p></article>",
            "text/html", url,
        )
        with (
            mock.patch.dict(portal_crawler.PORTALS, {self.domain.domain: spec}),
            mock.patch.object(portal_crawler, "_robots_allows", return_value=True),
            mock.patch.object(portal_crawler, "_get", side_effect=[
                feed, portal_crawler.PortalCrawlError("HTTP 503"), feed, article,
            ]),
        ):
            first = self._scan()
            self.assertEqual(first["new_mentions"], 1)
            mention = Mention.objects.get(project=self.project, source_url=url)
            payload = mention.raw_payload
            self.assertIn("Harga sembako stabil menurut warga", payload.payload)
            captured = (mention.collected_at, mention.payload_checksum, payload.payload)
            second = self._scan()

        self.assertEqual(second["new_mentions"], 0)
        self.assertEqual(Mention.objects.filter(project=self.project).count(), 1)
        mention.refresh_from_db()
        self.assertEqual(
            (mention.collected_at, mention.payload_checksum, mention.raw_payload.payload),
            captured,
        )

    def test_identity_does_not_depend_on_collection_time(self):
        """Stated directly, because it is the property the whole file protects."""
        identity_before = source_identity_for(
            external_id=None,
            platform_slug="berita",
            author_handle="uji.portal",
            posted_at=None,
            content_snippet="judul. isi",
        )
        # Simulate a scan happening later: nothing about the inputs changes.
        identity_after = source_identity_for(
            external_id=None,
            platform_slug="berita",
            author_handle="uji.portal",
            posted_at=None,
            content_snippet="judul. isi",
        )
        self.assertEqual(identity_before, identity_after)

    def test_display_posted_at_is_still_filled_for_undated_items(self):
        """The column is non-null, so a value must exist even when the source gave none.

        This is the tension the fix has to hold: identity needs stability, the UI needs
        a date. They are resolved by hashing `None` and substituting a value only when
        writing the row.
        """
        with mock.patch.object(scraping, "_http_get", return_value=FEED_WITHOUT_DATES):
            self._scan()

        rows = Mention.objects.filter(project=self.project)
        self.assertEqual(rows.count(), 2)
        for row in rows:
            self.assertIsNotNone(row.posted_at)


class LatePayloadFillTest(TestCase):
    """A rescan of an already-stored article fills in a payload it never had.

    This is the case the real corpus is in: five mentions were collected before `0026`
    existed, so they have no payload. The provider still serves the same bytes. A
    rescan must attach them, and must not disturb a payload that is already there.
    """

    def setUp(self):
        self.platform = Platform.objects.create(
            slug="berita", display_name="Berita", method=Platform.METHOD_INTERNAL
        )
        self.tenant = Tenant.objects.create(name="Pemkab Uji")
        self.project = Project.objects.create(tenant=self.tenant, name="Uji Payload Telat")
        self.domain = MonitoredDomain.objects.create(
            project=self.project,
            domain="uji.portal",
            adapter="RSS",
            status=MonitoredDomain.STATUS_ACTIVE,
            feed_url="https://uji.portal/feed/",
        )
        self.keyword = MonitoringKeyword.objects.create(
            project=self.project, keyword="Kulon Progo", is_active=True
        )

    def _scan(self):
        with mock.patch.object(scraping, "_http_get", return_value=FEED_WITH_DATES):
            return scraping.run_scan(
                project=self.project,
                platform=self.platform,
                domains=[self.domain],
                keywords=[self.keyword],
            )

    def test_rescan_fills_a_payload_the_row_never_had(self):
        self._scan()
        mention = Mention.objects.get(project=self.project)

        # Simulate a row written before payloads existed.
        mention.payload_checksum = ""
        mention.save(update_fields=["payload_checksum"])
        mention.raw_payload.delete()
        self.assertFalse(Mention.objects.get(pk=mention.pk).payload_checksum)

        result = self._scan()

        self.assertEqual(result["new_mentions"], 0, "tidak boleh membuat baris baru")
        mention.refresh_from_db()
        self.assertTrue(mention.payload_checksum, "payload lama tidak terisi")
        self.assertTrue(mention.raw_payload.is_intact)

    def test_rescan_leaves_an_existing_payload_untouched(self):
        """The first capture is the evidence. A later scan must not restate it."""
        self._scan()
        mention = Mention.objects.get(project=self.project)
        first = mention.raw_payload
        first_checksum = first.checksum
        first_captured = first.captured_at

        self._scan()

        mention.refresh_from_db()
        self.assertEqual(mention.raw_payload.checksum, first_checksum)
        self.assertEqual(mention.raw_payload.captured_at, first_captured)
        self.assertEqual(mention.payload_checksum, first_checksum)
