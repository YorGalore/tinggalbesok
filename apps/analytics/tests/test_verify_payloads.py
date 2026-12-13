"""`verify_payloads`: the command that recomputes a stored checksum (#46).

UAT task A3 asks a participant whether a mention's raw payload is still what was
collected. The evidence panel shows only the stored checksum; this command is what
recomputes it from the stored bytes and compares the two.
"""
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from apps.analytics.models import Mention, MentionRawPayload
from apps.analytics.payloads import store_payload
from apps.core.models import Platform, Project, Tenant


class VerifyPayloadsCommandTest(TestCase):
    def setUp(self):
        tenant = Tenant.objects.create(name="Pemkab Kulon Progo")
        self.project = Project.objects.create(tenant=tenant, name="Pemantauan")
        self.platform = Platform.objects.create(
            slug="berita", display_name="Berita Daring", method=Platform.METHOD_INTERNAL
        )
        self.intact = self._mention("utuh")
        store_payload(self.intact, "<item><title>Pengawasan pangan</title></item>")

        self.altered = self._mention("diubah")
        store_payload(self.altered, "<item><title>Petani menanti</title></item>")
        raw = MentionRawPayload.objects.get(mention=self.altered)
        # The same one-byte edit the UAT copy makes for U5: `update()` leaves both
        # stored checksums as they were, so only a recomputation can notice.
        MentionRawPayload.objects.filter(pk=raw.pk).update(payload=raw.payload + " ")

        self.no_payload = self._mention("tanpa muatan")

    def _mention(self, text):
        return Mention.objects.create(
            project=self.project, platform=self.platform, author_handle="@portal",
            content_snippet=text, sentiment=Mention.SENTIMENT_NEUTRAL,
            posted_at=timezone.now(),
        )

    def _run(self, *ids):
        out = StringIO()
        call_command("verify_payloads", *[str(i) for i in ids], stdout=out)
        return out.getvalue().splitlines()

    def _stored(self):
        return (
            list(MentionRawPayload.objects.order_by("pk").values_list("payload", "checksum")),
            list(Mention.objects.order_by("pk").values_list("payload_checksum", flat=True)),
        )

    def test_each_mention_gets_one_verdict_line(self):
        missing = Mention.objects.order_by("-pk").first().pk + 1000
        lines = self._run(self.intact.pk, self.altered.pk, self.no_payload.pk, missing)
        self.assertEqual(lines, [
            f"{self.intact.pk}: cocok",
            f"{self.altered.pk}: tidak cocok",
            f"{self.no_payload.pk}: tidak ada muatan",
            f"{missing}: tidak ditemukan",
        ])

    def test_a_checksum_that_disagrees_with_its_copy_is_not_a_match(self):
        Mention.objects.filter(pk=self.intact.pk).update(payload_checksum="0" * 64)
        self.assertEqual(self._run(self.intact.pk), [f"{self.intact.pk}: tidak cocok"])

    def test_the_command_only_reads(self):
        before = self._stored()
        self._run(self.intact.pk, self.altered.pk, self.no_payload.pk)
        self.assertEqual(self._stored(), before)
