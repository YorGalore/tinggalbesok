"""Real, live news scraping: fetches RSS feeds over HTTP and turns matching
items into `analytics.Mention` rows. No mocked/simulated network calls —
only the automated test suite stubs `fetch_feed` at the network boundary.
"""
import http.client
import logging
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

from django.db import models as django_models
from django.utils import timezone

from apps.analytics import actors, taxonomy
from apps.analytics.identity import source_identity_for
from apps.analytics.models import Author, Mention
from apps.analytics.nlp import default_pipeline
from apps.analytics.payloads import store_payload

from . import portal_crawler

logger = logging.getLogger(__name__)

USER_AGENT = "PantauNewsBot/1.0 (+https://pantau.local; monitoring console)"
FETCH_TIMEOUT_SECONDS = 10
MAX_ITEMS_PER_SOURCE = 40

TAG_RE = re.compile(r"<[^>]+>")
WORD_RE = re.compile(r"[a-zA-Z]+")

POSITIVE_WORDS = {
    "bagus", "baik", "berhasil", "sukses", "meningkat", "membaik", "positif",
    "apresiasi", "dukungan", "capaian", "prestasi", "unggul", "lancar",
    "manfaat", "optimis", "puas", "solusi", "efektif", "membantu", "naik",
}
NEGATIVE_WORDS = {
    "buruk", "gagal", "krisis", "turun", "menurun", "negatif", "korupsi",
    "kecewa", "protes", "tolak", "kritik", "masalah", "rusak", "bencana",
    "darurat", "kesulitan", "kerugian", "konflik", "ancaman", "marah",
}


class ScrapeError(Exception):
    pass


def _http_get(url):
    if not url.startswith(("http://", "https://")):
        raise ScrapeError(f"skema URL tidak didukung: {url}")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
            return response.read()
    except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
        raise ScrapeError(str(exc)) from exc


def check_reachable(url):
    """Real connectivity probe used by the "Uji Koneksi" button."""
    try:
        _http_get(url)
    except ScrapeError:
        return False
    return True


def _parse_pub_date(raw):
    """Return the feed's stated publication time, or `None` if it stated none.

    Returning `timezone.now()` here would make the mention's identity depend on when
    the scan ran, because `source_identity` hashes `posted_at`. An item with no
    `<pubDate>` would then get a new identity on every scan and accumulate one row per
    collection instead of deduplicating. `None` is the honest answer and is what
    ingestion uses to pick a display value *after* the identity is computed.
    """
    if not raw:
        return None
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.get_default_timezone())
    return parsed


def fetch_feed(feed_url):
    """Fetch and parse a real RSS 2.0 feed. Returns a list of item dicts."""
    raw = _http_get(feed_url)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ScrapeError(f"gagal mengurai RSS: {exc}") from exc

    items = []
    for node in root.findall(".//item")[:MAX_ITEMS_PER_SOURCE]:
        title = (node.findtext("title") or "").strip()
        link = (node.findtext("link") or "").strip()
        description = TAG_RE.sub("", node.findtext("description") or "").strip()
        items.append({
            "title": title,
            "link": link,
            "description": description,
            "posted_at": _parse_pub_date(node.findtext("pubDate")),
            # The provider's own `<item>` element, unmodified, carried through for the
            # payload store (F-02). Measured: ~1.5 KB per item versus ~72 KB for the
            # whole feed, so storing per item is 49x cheaper and is also the only
            # granularity that makes sense — a mention corresponds to one item, and a
            # checksum over the whole feed would change every time any *other* article
            # was published, making every stored payload look tampered with.
            "_raw": ET.tostring(node, encoding="unicode"),
        })
    return items


def score_sentiment(text):
    words = set(WORD_RE.findall(text.lower()))
    positive_hits = len(words & POSITIVE_WORDS)
    negative_hits = len(words & NEGATIVE_WORDS)
    if positive_hits > negative_hits:
        return Mention.SENTIMENT_POSITIVE
    if negative_hits > positive_hits:
        return Mention.SENTIMENT_NEGATIVE
    return Mention.SENTIMENT_NEUTRAL


def _emotion_for_sentiment(sentiment):
    return {
        Mention.SENTIMENT_POSITIVE: Mention.EMOTION_JOY,
        Mention.SENTIMENT_NEGATIVE: Mention.EMOTION_ANGER,
    }.get(sentiment, Mention.EMOTION_TRUST)


def run_scan(project, platform, domains, keywords):
    """Fetch every configured source and persist real keyword-matching articles."""
    active_keywords = [k for k in keywords if k.is_active]
    new_mentions = 0
    sources_scanned = 0
    errors = []
    gained_matches = {}
    classifier = default_pipeline()

    for domain in domains:
        if not domain.feed_url:
            continue
        sources_scanned += 1
        try:
            if domain.adapter.strip().lower() == "rss":
                items = fetch_feed(domain.feed_url)
            else:
                items = portal_crawler.crawl(
                    domain, [keyword.keyword for keyword in active_keywords]
                )
        except (ScrapeError, portal_crawler.PortalCrawlError) as exc:
            errors.append(f"{domain.domain}: {exc}")
            domain.status = domain.STATUS_NEEDS_REVIEW
            domain.last_tested_at = timezone.now()
            domain.save(update_fields=["status", "last_tested_at"])
            continue

        domain.status = domain.STATUS_ACTIVE
        domain.last_tested_at = timezone.now()
        domain.save(update_fields=["status", "last_tested_at"])

        # The same article URL can yield a feed entry on one scan and a full
        # article on the next. Reuse the first capture within this news source
        # before falling back to the existing content-based identity.
        articles_by_url = {}
        existing = Mention.objects.filter(
            project=project,
            platform=platform,
            author_handle=domain.domain,
            content_type=Mention.CONTENT_POST,
            is_scraped=True,
            source_url__in={item["link"] for item in items if item["link"]},
        ).order_by("pk")
        for mention in existing:
            articles_by_url.setdefault(mention.source_url, mention)

        for item in items:
            if not item["link"]:
                continue
            body = item.get("body", "")
            haystack = f"{item['title']} {item['description']} {body}".lower()
            matched_keyword = next(
                (k for k in active_keywords if k.keyword.lower() in haystack), None
            )
            if matched_keyword is None:
                continue

            mention = articles_by_url.get(item["link"])
            created = False
            if mention is None:
                classification = classifier.classify(haystack)
                author, _ = Author.objects.get_or_create(
                    platform=platform,
                    handle=domain.domain,
                    defaults={"display_name": domain.domain},
                )
                # Hash the stored snippet and the source's stated date. Substituting
                # the scan time before hashing would duplicate undated articles.
                snippet = f"{item['title']}. {body or item['description']}"[:8000]
                posted_at = item.get("posted_at")
                identity = source_identity_for(
                    external_id=None,
                    platform_slug=platform.slug,
                    author_handle=domain.domain,
                    posted_at=posted_at,
                    content_snippet=snippet,
                )
                mention, created = Mention.objects.get_or_create(
                    project=project,
                    source_identity=identity,
                    defaults={
                        "platform": platform,
                        "author": author,
                        "author_handle": domain.domain,
                        "content_snippet": snippet,
                        "sentiment": classification.sentiment,
                        "sentiment_confidence": classification.confidence,
                        "sentiment_model": classification.model_version,
                        "emotion": (
                            classification.emotions[0]
                            if classification.emotions else _emotion_for_sentiment(classification.sentiment)
                        ),
                        "emotion_labels": classification.emotions,
                        # Use the scan time only for display, never for identity.
                        "posted_at": posted_at or timezone.now(),
                        "collected_at": timezone.now(),
                        "collector": platform.method or "",
                        "source_url": item["link"],
                        "is_political": False,
                        "matched_keyword": matched_keyword.keyword,
                        "is_scraped": True,
                    },
                )
                articles_by_url[item["link"]] = mention
            # Payload capture is keyed on "does this row have one yet", not on "was this
            # row just created". The two differ for every mention collected before
            # `0026`: those rows have no payload and never will unless a later scan
            # fills it in, even though the provider is still serving the same bytes.
            #
            # Never overwriting an existing payload is the other half of the rule. The
            # stored `captured_at` and `checksum` describe the first time PANTAU held
            # these bytes; replacing them with a later capture would silently restate
            # when the evidence was taken.
            if not mention.payload_checksum:
                raw_item = item.get("_raw")
                if raw_item:
                    try:
                        store_payload(mention, raw_item)
                    except ValueError as exc:
                        logger.warning(
                            "Payload untuk mention %s ditolak: %s", mention.pk, exc
                        )
            if created:
                taxonomy.auto_label(mention)
                actors.tag_mention(mention)
                actors.tag_program(mention)
                new_mentions += 1
                gained_matches[matched_keyword.id] = gained_matches.get(matched_keyword.id, 0) + 1

    for keyword in active_keywords:
        gained = gained_matches.get(keyword.id, 0)
        if gained:
            keyword.match_count = django_models.F("match_count") + gained
            keyword.save(update_fields=["match_count"])

    return {
        "sources_scanned": sources_scanned,
        "new_mentions": new_mentions,
        "errors": errors,
    }
