"""What happens around a saved lead: the Turnstile check before it, the n8n notification after it."""
import hashlib
import hmac
import json
import logging
import threading

import requests
from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from .models import Lead

log = logging.getLogger(__name__)

TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
HTTP_TIMEOUT = (3.05, 10)   # seconds to connect, seconds to wait for the answer


# ---------------------------------------------------------------- Turnstile
def turnstile_passed(token, ip=None):
    """True only when Cloudflare confirms the token. Missing keys, a missing token, a network error or
    an unexpected answer all mean False: the check fails closed. The one exception is the explicit
    TURNSTILE_BYPASS switch, which settings.py only allows together with DEBUG (local work and tests)."""
    if settings.TURNSTILE_BYPASS:
        return True
    if not settings.TURNSTILE_SECRET_KEY or not settings.TURNSTILE_SITE_KEY:
        log.error("Turnstile keys are not set: every quote request is refused until they are.")
        return False
    if not token:
        return False
    try:
        data = {"secret": settings.TURNSTILE_SECRET_KEY, "response": token[:2048]}
        if ip:
            data["remoteip"] = ip
        answer = requests.post(TURNSTILE_VERIFY_URL, data=data, timeout=HTTP_TIMEOUT)
        answer.raise_for_status()
        return answer.json().get("success") is True
    except Exception:  # noqa: BLE001 — any doubt is a failed check
        log.exception("Turnstile verification could not be completed")
        return False


# ---------------------------------------------------------------- n8n notification
def payload_for(lead):
    """What n8n receives. The visitor's IP and user agent stay in the database."""
    return {
        "id": str(lead.uuid), "created_at": lead.created_at.isoformat(), "site": "opal-galaxy",
        "name": lead.name, "phone": lead.phone, "customer_type": lead.customer_type,
        "product": lead.product, "brand": lead.brand, "page_product": lead.page_product,
        "page_brand": lead.page_brand, "quantity": lead.quantity, "emirate": lead.emirate,
        "installation": lead.installation, "notes": lead.notes, "language": lead.language,
        "ref_code": lead.ref_code, **{f: getattr(lead, f) for f in Lead.ATTRIBUTION_FIELDS},
    }


def sign(body, secret):
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def deliver(lead_id):
    """Send one pending lead to the webhook. Returns True if it was sent by this call.

    The row is locked for the length of the call and locked rows are skipped, so the request that
    saved the lead and the hourly resend command can never both send it. The Idempotency-Key is the
    lead's UUID, the same on every attempt, for the one case no lock can cover: n8n accepted the
    request but its answer was lost. A failure of any kind leaves the lead pending for the next run."""
    if not settings.N8N_LEAD_WEBHOOK_URL or not settings.N8N_WEBHOOK_SECRET:
        return False
    try:
        with transaction.atomic():
            lead = (Lead.objects.select_for_update(skip_locked=True)
                    .filter(pk=lead_id, notification_status=Lead.PENDING).first())
            if lead is None:   # already sent, a legacy row, or another process is sending it right now
                return False
            body = json.dumps(payload_for(lead), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            answer = requests.post(
                settings.N8N_LEAD_WEBHOOK_URL, data=body, timeout=HTTP_TIMEOUT,
                headers={"Content-Type": "application/json; charset=utf-8",
                         "X-Opal-Signature": sign(body, settings.N8N_WEBHOOK_SECRET),
                         "Idempotency-Key": str(lead.uuid)})
            answer.raise_for_status()
            lead.notification_status, lead.notified_at = Lead.SENT, timezone.now()
            lead.save(update_fields=["notification_status", "notified_at"])
            return True
    except Exception as error:  # noqa: BLE001 — the lead is saved; the resend command will try again
        # Only the error type is logged: a requests error message can carry the webhook address.
        log.error("Lead %s: webhook delivery failed (%s); it stays pending.", lead_id, type(error).__name__)
        return False


def _deliver_in_thread(lead_id):
    try:
        deliver(lead_id)
    finally:
        connection.close()   # the thread's own database connection


def notify_after_commit(lead):
    """Send the lead to n8n once the transaction that saved it has committed, without making the
    visitor wait for n8n: the form's answer never depends on the webhook."""
    lead_id = lead.pk
    transaction.on_commit(
        lambda: threading.Thread(target=_deliver_in_thread, args=(lead_id,), daemon=True).start())
