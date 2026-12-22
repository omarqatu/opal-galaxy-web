"""What the AI metadata has cost.

    python manage.py report_ai_usage
    python manage.py report_ai_usage --days 30
    python manage.py report_ai_usage --batch <uuid>

Answered from this database rather than a provider dashboard, because the question people
actually ask is "what did the gallery cost last month", and the dashboard does not know which
calls were the gallery's.

Failed calls are included. One that reached Gemini and came back unusable was billed just the
same, and a report that counted only successes would understate the bill.
"""
from django.core.management.base import BaseCommand
from django.db.models import Count, Sum
from django.utils import timezone

from sitemcp.ai import PRICES_CHECKED_ON
from sitemcp.models import PhotoBatchItem, PublicationRecord


class Command(BaseCommand):
    help = "Report tokens and cost for AI-generated gallery metadata."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=0,
                            help="Only the last N days (default: everything)")
        parser.add_argument("--batch", default="", help="Only this batch uuid")

    def handle(self, *args, **options):
        items = PhotoBatchItem.objects.filter(ai_calls__gt=0)
        if options["days"]:
            items = items.filter(created__gte=timezone.now()
                                 - timezone.timedelta(days=options["days"]))
        if options["batch"]:
            items = items.filter(batch__uuid=options["batch"])

        totals = items.aggregate(photographs=Count("pk"), calls=Sum("ai_calls"),
                                 tokens_in=Sum("ai_tokens_in"), tokens_out=Sum("ai_tokens_out"),
                                 cost=Sum("ai_cost_usd"), seconds=Sum("ai_seconds"),
                                 blind=Sum("ai_calls_without_usage"))
        if not totals["photographs"]:
            self.stdout.write("No AI calls recorded for that selection.")
            return

        self.stdout.write(f"photographs described : {totals['photographs']}")
        self.stdout.write(f"calls made            : {totals['calls']}")
        self.stdout.write(f"tokens in / out       : {totals['tokens_in']:,} / "
                          f"{totals['tokens_out']:,}")
        self.stdout.write(f"time spent waiting    : {totals['seconds']:.1f}s")
        blind = totals["blind"] or 0
        floor = "at least " if blind else ""
        if totals["cost"] is None:
            self.stdout.write("cost                  : not priced for these models")
        else:
            self.stdout.write(f"cost                  : {floor}${totals['cost']:.4f}")
            per = totals["cost"] / totals["photographs"]
            self.stdout.write(f"cost per photograph   : {floor}${per:.4f}")
        if blind:
            self.stdout.write(
                f"\n{blind} call(s) reported no usage, so their cost could not be read. "
                "The figures above are a floor, not a total.")

        self.stdout.write("\nby model:")
        for row in (items.values("ai_model")
                    .annotate(n=Count("pk"), cost=Sum("ai_cost_usd"),
                              tin=Sum("ai_tokens_in"), tout=Sum("ai_tokens_out"))
                    .order_by("-n")):
            cost = f"${row['cost']:.4f}" if row["cost"] is not None else "unpriced"
            self.stdout.write(f"  {row['ai_model'] or '(none)':<28} {row['n']:>4} photo(s)  "
                              f"{row['tin']:>9,} in  {row['tout']:>8,} out  {cost}")

        unpriced = items.filter(ai_cost_usd__isnull=True).exclude(ai_model="").values_list(
            "ai_model", flat=True).distinct()
        if unpriced:
            self.stdout.write(f"\nNo recorded price for: {', '.join(sorted(set(unpriced)))}. "
                              f"Prices in sitemcp/ai.py were read on {PRICES_CHECKED_ON}; add the "
                              "model there to see its cost.")

        published = PublicationRecord.objects.count()
        self.stdout.write(f"\nphotographs published to the gallery, all time: {published}")
