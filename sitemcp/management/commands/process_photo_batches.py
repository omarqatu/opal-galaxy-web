"""Describe uploaded photographs that are still waiting for metadata.

    python manage.py process_photo_batches

Meant to run on a schedule, like resend_unnotified_leads. Safe to run at any time and alongside
the website: each item is locked while it is described and locked rows are skipped, so two runs
never describe the same photograph twice.

Resumable and idempotent by construction. An item moves pending -> ready or pending -> failed, and
only pending items are picked up, so an interrupted run leaves work for the next one rather than
half-finished state. A failed item records why and can be retried from the review page.
"""
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Sum

# Imported as a module, not as names. `from ... import get_provider` binds this module's own
# reference at import time, which makes the provider impossible to substitute afterwards --
# and makes a test that patches it pass or fail depending on import order.
from sitemcp import ai
from sitemcp.ai import ProviderError
from sitemcp.models import PhotoBatch, PhotoBatchItem

#: After this many failures an item stops being retried automatically. A person can still retry it.
MAX_ATTEMPTS = 3


class Command(BaseCommand):
    help = "Generate suggested bilingual metadata for uploaded photographs that have none."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50,
                            help="Most photographs to describe in one run (default 50)")
        parser.add_argument("--batch", default="", help="Only this batch uuid")

    def handle(self, *args, **options):
        try:
            provider = ai.get_provider()
        except ProviderError as problem:
            self.stdout.write(f"No usable AI provider: {problem}")
            return

        waiting = PhotoBatchItem.objects.filter(
            status=PhotoBatchItem.PENDING, attempts__lt=MAX_ATTEMPTS,
            batch__status__in=PhotoBatch.OPEN_STATUSES)
        if options["batch"]:
            waiting = waiting.filter(batch__uuid=options["batch"])
        ids = list(waiting.order_by("created", "pk").values_list("pk", flat=True)[:options["limit"]])

        described = failed = 0
        for item_id in ids:
            outcome = self._describe_one(item_id)
            described += outcome == "ready"
            failed += outcome == "failed"

        for batch_id in set(PhotoBatchItem.objects.filter(pk__in=ids)
                            .values_list("batch_id", flat=True)):
            PhotoBatch.objects.get(pk=batch_id).refresh_status()

        spent = (PhotoBatchItem.objects.filter(pk__in=ids)
                 .aggregate(cost=Sum("ai_cost_usd"))["cost"])
        summary = f"{described} described, {failed} failed, provider {provider.name}."
        if provider.bills:
            summary += (f" Spend on this run: ${spent:.4f}." if spent is not None
                        else " Spend on this run: not priced for this model.")
        self.stdout.write(summary)

    def _describe_one(self, item_id) -> str:
        with transaction.atomic():
            item = (PhotoBatchItem.objects.select_for_update(skip_locked=True)
                    .filter(pk=item_id, status=PhotoBatchItem.PENDING).first())
            if item is None:
                return "skipped"          # another run has it
            if item.human_edited_at is not None:
                # Somebody wrote this text while the item was queued. A suggestion is worth less
                # than a sentence a person typed, so the suggestion is dropped, not the sentence.
                item.status = PhotoBatchItem.READY
                item.error = ""
                item.save(update_fields=["status", "error", "attempts", "updated"])
                return "ready"
            item.attempts += 1
            try:
                if not item.path.exists():
                    raise ProviderError("the uploaded file is no longer in private storage")
                ai.describe_item(item)
                item.status = PhotoBatchItem.READY
                item.error = ""
                item.save()
                return "ready"
            except ProviderError as problem:
                # A description failure is not a photograph failure: the file stays, the person
                # writes the text by hand, and the item becomes publishable once they do.
                #
                # A call that reached the provider and then returned something unusable was still
                # billed, so its usage is recorded here too. A spend report that counted only
                # successful calls would understate the bill, which is the opposite of useful.
                item.record_ai_usage(getattr(problem, "usage", None) or {})
                item.status = PhotoBatchItem.FAILED
                item.error = str(problem)[:300]
                item.save()
                return "failed"
