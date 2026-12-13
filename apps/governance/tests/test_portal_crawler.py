from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase

from apps.core.demo_kulon_progo import DOMAINS
from apps.governance import portal_crawler


class PortalRegistryTest(SimpleTestCase):
    def test_all_kulon_progo_demo_publishers_have_adapters(self):
        self.assertSetEqual(
            set(portal_crawler.PORTALS),
            {domain for domain, _adapter, _feed_url in DOMAINS},
        )

    def test_a_publisher_that_answers_403_on_every_scan_is_not_registered(self):
        # www.bisnis.com answered 403 on 25 Oct and again on 9 Dec 2026, so every
        # collection cycle only added a failed CollectionRun (issue #6)
        self.assertNotIn("www.bisnis.com", portal_crawler.PORTALS)

    def test_feed_portals_for_issue_7_are_registered(self):
        # five Kulon Progo OPD sites and the DIY DPRD publish an open RSS feed (issue #7)
        opd = ("setwan", "dinkes", "pendidikan", "pertanian", "dishub")
        expected = {
            f"{name}.kulonprogokab.go.id": (
                f"https://{name}.kulonprogokab.go.id/rss.xml",
                f"https://{name}.kulonprogokab.go.id/publikasi/detail/",
            )
            for name in opd
        }
        expected["dprd-diy.jogjaprov.go.id"] = (
            "https://dprd-diy.jogjaprov.go.id/feed/",
            "https://dprd-diy.jogjaprov.go.id/",
        )
        seeded = {domain: (adapter, url) for domain, adapter, url in DOMAINS}

        for domain, (feed_url, prefix) in expected.items():
            with self.subTest(domain=domain):
                self.assertIn(domain, portal_crawler.PORTALS)
                spec = portal_crawler.PORTALS[domain]
                self.assertEqual(spec.strategy, "rss")
                self.assertEqual(spec.start_url, feed_url)
                self.assertEqual(spec.article_prefixes, (prefix,))
                self.assertEqual(seeded.get(domain), ("portal-rss", feed_url))

    @mock.patch("apps.governance.portal_crawler._get")
    @mock.patch("apps.governance.portal_crawler._robots_allows", return_value=True)
    def test_reachable_uses_registered_starter(self, mock_robots, mock_get):
        domain = mock.Mock(domain="rri.co.id", feed_url="")
        mock_get.return_value = (b"<rss />", "application/xml", "https://rri.co.id/rss")

        self.assertTrue(portal_crawler.check_reachable(domain))
        mock_robots.assert_called_once_with("https://rri.co.id/rss")
        mock_get.assert_called_once_with("https://rri.co.id/rss")


class PortalParserTest(SimpleTestCase):
    def test_rss_parser_reads_full_content(self):
        raw = b"""<?xml version='1.0'?><rss xmlns:content='urn:content'><channel><item>
        <title>Pemkab Kulon Progo berhasil</title><link>https://example.id/a</link>
        <description><![CDATA[Ringkasan berita]]></description>
        <content:encoded><![CDATA[<p>Isi artikel yang lengkap untuk dianalisis.</p>]]></content:encoded>
        <pubDate>Wed, 15 Jul 2026 09:00:00 +0700</pubDate>
        </item></channel></rss>"""
        item = portal_crawler.parse_rss(raw)[0]
        self.assertEqual(item["title"], "Pemkab Kulon Progo berhasil")
        self.assertEqual(item["body"], "Isi artikel yang lengkap untuk dianalisis.")
        self.assertEqual(item["posted_at"].year, 2026)

    def test_news_sitemap_parser_reads_title_date_and_url(self):
        raw = b"""<urlset xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'
        xmlns:news='http://www.google.com/schemas/sitemap-news/0.9'><url>
        <loc>https://example.id/a</loc><news:news>
        <news:publication_date>2026-07-15T09:00:00+07:00</news:publication_date>
        <news:title>Bupati Kulon Progo membuka acara</news:title>
        </news:news></url></urlset>"""
        item = portal_crawler.parse_sitemap(raw)[0]
        self.assertEqual(item["link"], "https://example.id/a")
        self.assertIn("Bupati Kulon Progo", item["title"])
        self.assertEqual(item["posted_at"].year, 2026)

    def test_article_parser_prefers_newsarticle_jsonld(self):
        raw = b"""<html><head><script type='application/ld+json'>
        {"@type":"NewsArticle","headline":"Judul JSON-LD",
        "datePublished":"2026-07-15T09:00:00+07:00",
        "description":"Ringkasan", "articleBody":"Isi lengkap berita."}
        </script></head><body><h1>Judul tampilan</h1></body></html>"""
        article = portal_crawler.parse_article(raw, "text/html; charset=utf-8")
        self.assertEqual(article["title"], "Judul JSON-LD")
        self.assertEqual(article["body"], "Isi lengkap berita.")


class PortalCrawlTest(SimpleTestCase):
    @mock.patch.object(
        portal_crawler, "_get",
        side_effect=portal_crawler.PortalCrawlError(
            "gagal membuka https://example.id/robots.txt: HTTP Error 404: Not Found"
        ),
    )
    def test_missing_robots_file_allows_public_resource(self, _get):
        self.assertTrue(portal_crawler._robots_allows("https://example.id/feed/"))

    @mock.patch.object(portal_crawler, "_robots_allows", return_value=True)
    @mock.patch.object(portal_crawler, "_get")
    def test_listing_opens_only_keyword_matching_article(self, get, _robots):
        listing = b"""<a href='/berita/a'>Bupati Kulon Progo membuka acara</a>
        <a href='/berita/b'>Pertandingan sepak bola</a>"""
        article = b"""<article><h1>Bupati Kulon Progo membuka acara</h1>
        <p>Pemerintah Kabupaten Kulon Progo menjelaskan program kepada warga.</p></article>"""
        get.side_effect = [
            (listing, "text/html; charset=utf-8", "https://test.portal/"),
            (article, "text/html; charset=utf-8", "https://test.portal/berita/a"),
        ]
        spec = portal_crawler.PortalSpec(
            "listing", "https://test.portal/", ("https://test.portal/berita/",)
        )
        domain = SimpleNamespace(domain="test.portal", feed_url="")
        with mock.patch.dict(portal_crawler.PORTALS, {"test.portal": spec}):
            items = portal_crawler.crawl(domain, ["Bupati Kulon Progo"])

        self.assertEqual(len(items), 1)
        self.assertIn("Pemerintah Kabupaten", items[0]["body"])
        self.assertEqual(get.call_count, 2)
        # The article response is what actually contained this article's text, so it is
        # what must be carried as the raw payload.
        self.assertIn(b"Pemerintah Kabupaten", items[0]["_raw"])

    def test_listing_does_not_invent_a_publication_date(self):
        """A listing page states no date for its links, and the parser must not make one up.

        `source_identity` hashes `posted_at`. A fabricated `timezone.now()` therefore
        gives the same article a new identity on every scan, so deduplication fails and
        the article is stored again each time. `None` is the honest value; `crawl()`
        replaces it only if the article itself states a date.
        """
        listing = b"<a href='/berita/a'>Bupati Kulon Progo membuka acara</a>"
        items = portal_crawler.parse_listing(listing, "https://test.portal/")

        self.assertEqual(len(items), 1)
        self.assertIsNone(items[0]["posted_at"])

    def test_listing_article_without_a_date_stays_undated(self):
        """The same guarantee through `crawl()`, where the article is fetched."""
        listing = b"<a href='/berita/a'>Bupati Kulon Progo membuka acara</a>"
        article = b"""<article><h1>Bupati Kulon Progo membuka acara</h1>
        <p>Pemerintah Kabupaten Kulon Progo menjelaskan program kepada warga.</p></article>"""
        spec = portal_crawler.PortalSpec(
            "listing", "https://test.portal/", ("https://test.portal/berita/",)
        )
        domain = SimpleNamespace(domain="test.portal", feed_url="")
        with mock.patch.object(portal_crawler, "_robots_allows", return_value=True):
            with mock.patch.object(
                portal_crawler, "_get", side_effect=[
                    (listing, "text/html; charset=utf-8", "https://test.portal/"),
                    (article, "text/html; charset=utf-8", "https://test.portal/berita/a"),
                ]
            ):
                with mock.patch.dict(portal_crawler.PORTALS, {"test.portal": spec}):
                    items = portal_crawler.crawl(domain, ["Bupati Kulon Progo"])

        self.assertEqual(len(items), 1)
        self.assertIsNone(
            items[0]["posted_at"],
            "tanggal karangan membuat identitas berubah setiap pemindaian",
        )

    def test_rss_items_carry_their_own_xml_as_raw_payload(self):
        """The bug this pins: RSS items already have `body`, so `crawl()` never fetches
        an article and never sets `_raw`. Six mentions landed with an empty payload and
        the checksum of the empty string before this was caught.

        Capturing the node in `parse_rss` is the fix, because that is where the element
        is still in hand.
        """
        raw = b"""<rss><channel>
        <item><title>Bupati Kulon Progo tinjau pasar</title>
        <link>https://test.portal/berita/a</link>
        <description>Harga sembako stabil.</description>
        <pubDate>Mon, 20 Oct 2026 08:00:00 +0700</pubDate></item>
        </channel></rss>"""
        items = portal_crawler.parse_rss(raw)

        self.assertEqual(len(items), 1)
        self.assertTrue(items[0]["body"] or items[0]["description"])
        self.assertIn("_raw", items[0])
        self.assertIn("Bupati Kulon Progo", items[0]["_raw"])

    def test_rss_crawl_preserves_raw_payload_without_a_second_fetch(self):
        """An RSS listing that already carries the article body needs no second fetch.

        This mirrors the real feed that exposed the bug: `prolimannews.id` publishes
        `content:encoded`, so `parse_rss` produces a `body`, `crawl()` skips the article
        fetch, and the raw payload has to come from `parse_rss` or not at all.
        """
        feed = b"""<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
        <item><title>Bupati Kulon Progo tinjau pasar</title>
        <link>https://test.portal/berita/a</link>
        <description>Harga sembako stabil.</description>
        <content:encoded>Bupati Kulon Progo meninjau pasar dan memastikan harga stabil.</content:encoded>
        </item>
        </channel></rss>"""
        spec = portal_crawler.PortalSpec(
            "rss", "https://test.portal/feed/", ("https://test.portal/berita/",)
        )
        domain = SimpleNamespace(domain="test.portal", feed_url="https://test.portal/feed/")
        # `_robots_allows` also calls `_get`, so it is patched out entirely: the count
        # below is meant to measure article fetches, not robots probes.
        with mock.patch.object(portal_crawler, "_robots_allows", return_value=True):
            with mock.patch.object(
                portal_crawler,
                "_get",
                return_value=(feed, "application/rss+xml", "https://test.portal/feed/"),
            ) as get:
                with mock.patch.dict(portal_crawler.PORTALS, {"test.portal": spec}):
                    items = portal_crawler.crawl(domain, ["Bupati Kulon Progo"])

        self.assertEqual(len(items), 1)
        self.assertEqual(get.call_count, 1, "RSS dengan body tidak perlu ambil artikel")
        self.assertIn("Bupati Kulon Progo", items[0]["_raw"])

    def test_rss_without_body_stores_the_article_it_fetched(self):
        """When a second fetch does happen, that response is the payload.

        It is the response that actually contained the article's text, so it is the
        honest thing to keep — a checksum over the RSS stub would prove less.
        """
        feed = b"""<rss><channel>
        <item><title>Bupati Kulon Progo tinjau pasar</title>
        <link>https://test.portal/berita/a</link>
        <description>Harga sembako stabil.</description></item>
        </channel></rss>"""
        article = b"""<article><h1>Bupati Kulon Progo tinjau pasar</h1>
        <p>Pemerintah Kabupaten Kulon Progo memastikan harga sembako stabil.</p></article>"""
        spec = portal_crawler.PortalSpec(
            "rss", "https://test.portal/feed/", ("https://test.portal/berita/",)
        )
        domain = SimpleNamespace(domain="test.portal", feed_url="https://test.portal/feed/")
        with mock.patch.object(portal_crawler, "_robots_allows", return_value=True):
            with mock.patch.object(
                portal_crawler, "_get", side_effect=[
                    (feed, "application/rss+xml", "https://test.portal/feed/"),
                    (article, "text/html; charset=utf-8", "https://test.portal/berita/a"),
                ]
            ):
                with mock.patch.dict(portal_crawler.PORTALS, {"test.portal": spec}):
                    items = portal_crawler.crawl(domain, ["Bupati Kulon Progo"])

        self.assertEqual(len(items), 1)
        self.assertIn(b"Pemerintah Kabupaten", items[0]["_raw"])

    @mock.patch.object(portal_crawler, "_robots_allows", return_value=False)
    def test_denied_starter_fails_closed(self, _robots):
        domain = SimpleNamespace(domain="rri.co.id", feed_url="")
        with self.assertRaises(portal_crawler.PortalCrawlError):
            portal_crawler.crawl(domain, ["Kulon Progo"])

    def test_one_unreachable_article_page_keeps_the_other_items(self):
        """One 5xx on one article page must not discard the whole portal cycle (#42).

        A publisher that answers 503 for a single page cost every other item of that
        portal, and the run was written as failed. The feed already carried each item's
        own XML, title, description and date, so the item can survive with that.
        """
        feed = b"""<rss><channel>
        <item><title>Bupati Kulon Progo buka acara</title>
        <link>https://test.portal/berita/a</link>
        <pubDate>Thu, 26 Nov 2026 10:46:09 +0700</pubDate></item>
        <item><title>Bupati Kulon Progo tutup acara</title>
        <link>https://test.portal/berita/b</link>
        <pubDate>Thu, 26 Nov 2026 11:00:00 +0700</pubDate></item>
        </channel></rss>"""
        article_b = b"""<article><h1>Bupati Kulon Progo tutup acara</h1>
        <p>Pemerintah Kabupaten Kulon Progo menutup rangkaian acara.</p></article>"""
        spec = portal_crawler.PortalSpec(
            "rss", "https://test.portal/rss.xml", ("https://test.portal/berita/",)
        )
        domain = SimpleNamespace(domain="test.portal", feed_url="")
        with mock.patch.object(portal_crawler, "_robots_allows", return_value=True):
            with mock.patch.object(
                portal_crawler, "_get", side_effect=[
                    (feed, "application/rss+xml", "https://test.portal/rss.xml"),
                    portal_crawler.PortalCrawlError(
                        "gagal membuka https://test.portal/berita/a: "
                        "HTTP Error 503: Service Unavailable"
                    ),
                    (article_b, "text/html; charset=utf-8", "https://test.portal/berita/b"),
                ]
            ):
                with mock.patch.dict(portal_crawler.PORTALS, {"test.portal": spec}):
                    items = portal_crawler.crawl(domain, ["Bupati Kulon Progo"])

        self.assertEqual(len(items), 2, "item yang halamannya gagal tetap disimpan")
        # The failed page keeps the feed's own entry as its payload, not an empty one.
        self.assertIn("buka acara", items[0]["_raw"])
        self.assertIn(b"menutup rangkaian acara", items[1]["_raw"])

    @mock.patch.object(portal_crawler, "_robots_allows", return_value=True)
    @mock.patch.object(portal_crawler, "_get")
    def test_one_article_listed_twice_is_kept_once(self, get, _robots):
        """A feed that lists one article twice must not become two mentions (#43).

        dinkes.kulonprogokab.go.id served one article twice with pubDates 2.5 minutes
        apart. Identity hashes `posted_at`, so both copies were stored, and one article
        was counted twice.
        """
        feed = b"""<rss><channel>
        <item><title>Dinkes Kulon Progo gladi krisis kesehatan</title>
        <link>https://test.portal/berita/a</link>
        <pubDate>Thu, 26 Nov 2026 10:46:09 +0700</pubDate></item>
        <item><title>Dinkes Kulon Progo gladi krisis kesehatan</title>
        <link>https://test.portal/berita/a</link>
        <pubDate>Thu, 26 Nov 2026 10:43:38 +0700</pubDate></item>
        <item><title>Dinkes Kulon Progo buka layanan baru</title>
        <link>https://test.portal/berita/b</link>
        <pubDate>Thu, 26 Nov 2026 11:00:00 +0700</pubDate></item>
        </channel></rss>"""
        get.return_value = (feed, "application/rss+xml", "https://test.portal/rss.xml")
        spec = portal_crawler.PortalSpec(
            "rss", "https://test.portal/rss.xml", ("https://test.portal/berita/",)
        )
        domain = SimpleNamespace(domain="test.portal", feed_url="")
        with mock.patch.dict(portal_crawler.PORTALS, {"test.portal": spec}):
            items = portal_crawler.crawl(domain, ["Dinkes Kulon Progo"])

        self.assertEqual(
            [item["link"] for item in items],
            ["https://test.portal/berita/a", "https://test.portal/berita/b"],
        )


class PortalGetRetryTest(SimpleTestCase):
    """A 5xx is a hiccup and deserves one more try; a 4xx is an answer (#42)."""

    @staticmethod
    def _response(payload=b"<rss/>", url="https://test.portal/rss.xml"):
        response = mock.MagicMock()
        response.headers.get.return_value = "application/rss+xml"
        response.read.return_value = payload
        response.geturl.return_value = url
        opener = mock.MagicMock()
        opener.__enter__.return_value = response
        opener.__exit__.return_value = False
        return opener

    @staticmethod
    def _http_error(code, reason):
        return portal_crawler.urllib.error.HTTPError(
            "https://test.portal/rss.xml", code, reason, {}, None
        )

    @mock.patch.object(portal_crawler.time, "sleep")
    @mock.patch.object(portal_crawler.urllib.request, "urlopen")
    def test_a_503_is_tried_again_and_succeeds(self, urlopen, _sleep):
        urlopen.side_effect = [
            self._http_error(503, "Service Unavailable"),
            self._response(b"<rss><channel/></rss>"),
        ]

        payload, _content_type, _final_url = portal_crawler._get(
            "https://test.portal/rss.xml"
        )

        self.assertEqual(urlopen.call_count, 2)
        self.assertEqual(payload, b"<rss><channel/></rss>")

    @mock.patch.object(portal_crawler.time, "sleep")
    @mock.patch.object(portal_crawler.urllib.request, "urlopen")
    def test_a_404_is_an_answer_and_is_not_retried(self, urlopen, _sleep):
        urlopen.side_effect = [self._http_error(404, "Not Found")]

        with self.assertRaises(portal_crawler.PortalCrawlError):
            portal_crawler._get("https://test.portal/missing")

        self.assertEqual(urlopen.call_count, 1)

    @mock.patch.object(portal_crawler.time, "sleep")
    @mock.patch.object(portal_crawler.urllib.request, "urlopen")
    def test_a_5xx_that_keeps_failing_still_raises(self, urlopen, _sleep):
        urlopen.side_effect = [
            self._http_error(503, "Service Unavailable"),
            self._http_error(503, "Service Unavailable"),
        ]

        with self.assertRaises(portal_crawler.PortalCrawlError):
            portal_crawler._get("https://test.portal/rss.xml")

        self.assertEqual(urlopen.call_count, 2, "percobaan ulang terbatas, bukan tak terbatas")
