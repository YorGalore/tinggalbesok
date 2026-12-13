"""Recompute raw-payload checksums and compare them with the stored ones (F-02).

A stored checksum that nobody recomputes is decoration; this command recomputes it.
For each mention id it prints one verdict:

- ``cocok``: the checksum recomputed from the stored payload equals both stored
  values, ``MentionRawPayload.checksum`` and its copy ``Mention.payload_checksum``;
- ``tidak cocok``: any of the three differs;
- ``tidak ada muatan``: the mention has no stored payload;
- ``tidak ditemukan``: no mention has that id.

It only reads, so it is safe to run in front of a UAT participant (task A3 in
``docs/capstone/uat/skenario-uat.md``) and on any database.
"""
from django.core.management.base import BaseCommand

from apps.analytics.models import Mention, MentionRawPayload

MATCH = "cocok"
MISMATCH = "tidak cocok"
NO_PAYLOAD = "tidak ada muatan"
NOT_FOUND = "tidak ditemukan"


def verify(mention_id):
    """Return the verdict for one mention id."""
    copy = (
        Mention.objects.filter(pk=mention_id)
        .values_list("payload_checksum", flat=True)
        .first()
    )
    if copy is None:
        return NOT_FOUND
    raw = MentionRawPayload.objects.filter(mention_id=mention_id).first()
    if raw is None:
        return NO_PAYLOAD
    if raw.recompute_checksum() == raw.checksum == copy:
        return MATCH
    return MISMATCH


class Command(BaseCommand):
    help = (
        "Hitung ulang checksum muatan mentah dari isi yang tersimpan dan bandingkan "
        "dengan checksum yang tercatat. Hanya membaca."
    )

    def add_arguments(self, parser):
        parser.add_argument("mention_ids", nargs="+", type=int, metavar="mention_id")

    def handle(self, *args, mention_ids, **options):
        for mention_id in mention_ids:
            self.stdout.write(f"{mention_id}: {verify(mention_id)}")
