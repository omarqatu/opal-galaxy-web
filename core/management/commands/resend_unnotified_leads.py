"""Send every lead that is still waiting for the n8n webhook.

    python manage.py resend_unnotified_leads

Meant to run on a schedule (see README). Safe to run at any time and alongside the website: each lead
is locked while it is sent and locked leads are skipped, so a lead is never sent by two processes.
Only leads with the status "pending" are sent; "legacy" rows (from before notifications) never are.
"""
from django.conf import settings
from django.core.management.base import BaseCommand

from core.leads import deliver
from core.models import Lead


class Command(BaseCommand):
    help = "Send pending leads to the n8n webhook and mark the ones it accepts as sent."

    def handle(self, *args, **options):
        if not settings.N8N_LEAD_WEBHOOK_URL or not settings.N8N_WEBHOOK_SECRET:
            self.stdout.write("N8N_LEAD_WEBHOOK_URL and N8N_WEBHOOK_SECRET are not both set: nothing sent.")
            return
        ids = list(Lead.objects.filter(notification_status=Lead.PENDING).order_by("created_at", "pk")
                   .values_list("pk", flat=True))
        sent = sum(1 for lead_id in ids if deliver(lead_id))
        self.stdout.write(f"Pending leads: {len(ids)}. Sent: {sent}. Left for the next run: {len(ids) - sent}.")
