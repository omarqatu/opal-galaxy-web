"""Delete expired uploads and the originals of photographs that have been dealt with.

    python manage.py cleanup_photo_batches [--dry-run]

Retention, as agreed with Opal:

* an approved photograph's original leaves private storage after 7 days -- the published copy lives
  in Wagtail Images from the moment of approval, so the original is only a safety net;
* a rejected photograph's original goes after 7 days;
* a batch nobody came back to goes after 30 days;
* a completed batch's record goes after 180 days.

PublicationRecord is never touched here. It outlives all of this on purpose: it is the answer to
"who published this photograph and what did they confirm", and that question long outlives the
batch it came from.
"""
from django.core.management.base import BaseCommand
from django.utils import timezone

from sitemcp import storage
from sitemcp.models import RETENTION, PhotoBatch, PhotoBatchItem


class Command(BaseCommand):
    help = "Remove expired upload batches and the originals of reviewed photographs."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Report, change nothing")

    def handle(self, *args, **options):
        dry = options["dry_run"]
        now = timezone.now()
        freed = batches_removed = 0

        # A placed item's original is kept as long as a published one's: in both cases the
        # library photograph is its own copy, and the upload is only the record of its source.
        for status, age in ((PhotoBatchItem.APPROVED, RETENTION["approved_original"]),
                            (PhotoBatchItem.PLACED, RETENTION["approved_original"]),
                            (PhotoBatchItem.REJECTED, RETENTION["rejected"])):
            stale = PhotoBatchItem.objects.filter(status=status, reviewed_at__lt=now - age
                                                  ).exclude(stored_name="")
            for item in stale:
                if not dry:
                    storage.discard(item.batch.uuid, item.stored_name)
                    item.stored_name = ""
                    item.save(update_fields=["stored_name", "updated"])
                freed += 1

        abandoned = PhotoBatch.objects.filter(
            updated__lt=now - RETENTION["abandoned_batch"]
        ).exclude(status__in=[PhotoBatch.COMPLETED])
        completed = PhotoBatch.objects.filter(
            status=PhotoBatch.COMPLETED, completed_at__lt=now - RETENTION["completed_batch"])

        for batch in list(abandoned) + list(completed):
            if not dry:
                storage.discard_batch(batch.uuid)
                batch.delete()
            batches_removed += 1

        prefix = "would remove" if dry else "removed"
        self.stdout.write(f"{prefix}: {freed} original(s), {batches_removed} batch(es). "
                          "Publication records are kept.")
