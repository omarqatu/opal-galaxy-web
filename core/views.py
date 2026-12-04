import datetime
import logging
import re
import threading
from urllib.parse import urlsplit

import requests
from django.conf import settings
from django.db import connection
from django.http import Http404, HttpResponse, HttpResponseNotAllowed, HttpResponseServerError
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.utils import timezone, translation
from django.views.decorators.csrf import csrf_exempt

from catalog.models import Brand, ProductCategory
from .clientip import client_ip
from .models import Attribution, ClickLog, HomePage, QuoteRequest

log = logging.getLogger(__name__)


def _forward(qr_id):
    qr = QuoteRequest.objects.get(pk=qr_id)
    payload = {
        "id": qr.pk, "created": qr.created.isoformat(), "name": qr.name, "phone": qr.phone,
        "customer_type": qr.customer_type, "product": qr.product, "brand": qr.brand,
        "quantity": qr.quantity, "emirate": qr.emirate, "installation": qr.installation,
        "notes": qr.notes, "language": qr.language, "source_page": qr.source_page, "site": "opal-galaxy",
    }
    try:
        r = requests.post(settings.N8N_QUOTE_WEBHOOK, json=payload, timeout=10)
        r.raise_for_status()
        QuoteRequest.objects.filter(pk=qr.pk).update(forwarded=True)
    except Exception:  # noqa: BLE001 — the request is already saved; forwarding is best effort
        log.exception("Quote %s: n8n forward failed", qr.pk)


def _safe_back(request):
    ref = request.POST.get("source_page") or "/"
    parts = urlsplit(ref)
    path = parts.path if parts.path.startswith("/") and not parts.netloc else "/"
    return path


def quote_submit(request):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    back = _safe_back(request)
    p = request.POST
    if p.get("website"):  # honeypot: bots fill every field
        return redirect(f"{back}?sent=1#contact")
    phone = (p.get("phone") or "").strip()[:40]
    if len("".join(ch for ch in phone if ch.isdigit())) < 7:
        return redirect(f"{back}?sent=0#contact")
    try:
        qty = int(p.get("qty") or 0) or None
    except ValueError:
        qty = None
    qr = QuoteRequest.objects.create(
        name=(p.get("name") or "").strip()[:120], phone=phone,
        customer_type=(p.get("type") or "")[:20], product=(p.get("unit") or "")[:120],
        brand=(p.get("brand") or "")[:80], quantity=qty, emirate=(p.get("emirate") or "")[:40],
        installation=p.get("install") == "yes", notes=(p.get("notes") or "").strip()[:4000],
        language="ar" if p.get("lang") == "ar" else "en", source_page=back[:200],
    )
    if settings.N8N_QUOTE_WEBHOOK:
        threading.Thread(target=_forward, args=(qr.pk,), daemon=True).start()
    return redirect(f"{back}?sent=1#contact")


# ---------------------------------------------------------------- click log (WhatsApp and call buttons)
# Codes are made in the browser from this alphabet: no 0/O or 1/I, which are easy to confuse when read aloud.
REF_CODE = re.compile(r"^[A-HJ-NP-Z2-9]{4,5}$")
SESSION_ID = re.compile(r"^[A-Za-z0-9-]{8,36}$")
BOT_USER_AGENT = re.compile(
    r"bot[/;)]|\+https?://|crawl|spider|slurp|preview|scan|monitor|headless|lighthouse|pingdom|uptime|"
    r"facebookexternalhit|whatsapp/|curl/|wget/|python|java/|go-http|okhttp|axios|node-fetch|libwww|httpclient",
    re.IGNORECASE)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
_CLICK_COLUMNS = ("channel", "ref_code", "session_id", "ip", "user_agent", "created_at") + Attribution.ATTRIBUTION_FIELDS
_CLICK_CASTS = {"ip": "%s::inet", "created_at": "%s::timestamptz"}
_CLICK_SQL = """
    INSERT INTO {table} ({columns}) SELECT {values}
    WHERE NOT EXISTS (SELECT 1 FROM {table} WHERE session_id = %s AND ref_code = %s AND channel = %s
                      AND created_at > %s::timestamptz)
      AND (SELECT count(*) FROM {table} WHERE ip = %s::inet AND created_at > %s::timestamptz) < %s
""".format(table=connection.ops.quote_name(ClickLog._meta.db_table), columns=", ".join(_CLICK_COLUMNS),
           values=", ".join(_CLICK_CASTS.get(c, "%s") for c in _CLICK_COLUMNS))


def clean_text(value, limit):
    """Browser-supplied text made safe to store: one line, no control characters, cut to the column length."""
    return _CONTROL.sub(" ", str(value or "")).strip()[:limit]


def attribution_from(data):
    """The attribution fields of a submission, cleaned and cut to their column lengths."""
    return {f: clean_text(data.get(f), ClickLog._meta.get_field(f).max_length) for f in Attribution.ATTRIBUTION_FIELDS}


def same_origin(request):
    """True when the browser says the request was made by a page of this site."""
    origin = urlsplit(request.headers.get("Origin", ""))
    if origin.scheme not in ("http", "https") or not origin.netloc:
        return False
    return origin.netloc.lower() in {request.get_host().lower(), urlsplit(settings.SITE_BASE_URL).netloc.lower()}


@csrf_exempt   # sent by navigator.sendBeacon, which cannot carry the CSRF header; the Origin check replaces it
def click_log(request):
    """Record one WhatsApp or call click. The visitor is already on their way, so every outcome is an
    empty 204: nothing to wait for and nothing to learn from. A click is stored unless it is a repeat
    (same session, code and channel within 10 minutes) or its IP is over the hourly cap, and both
    checks are part of the one INSERT statement, which is the only query this view runs."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    done = HttpResponse(status=204)
    p = request.POST
    user_agent = clean_text(request.headers.get("User-Agent"), 300)
    channel, ref_code, session_id = p.get("channel"), p.get("ref_code", ""), p.get("session_id", "")
    if (not same_origin(request) or not user_agent or BOT_USER_AGENT.search(user_agent)
            or channel not in dict(ClickLog.CHANNELS)
            or not REF_CODE.match(ref_code) or not SESSION_ID.match(session_id)):
        return done
    now, ip = timezone.now(), client_ip(request)
    row = {"channel": channel, "ref_code": ref_code, "session_id": session_id, "ip": ip,
           "user_agent": user_agent, "created_at": now, **attribution_from(p)}
    params = [row[c] for c in _CLICK_COLUMNS] + [
        session_id, ref_code, channel, now - datetime.timedelta(minutes=10),
        ip, now - datetime.timedelta(hours=1), settings.CLICK_LOG_MAX_PER_IP_HOUR]
    try:
        with connection.cursor() as cursor:
            cursor.execute(_CLICK_SQL, params)
    except Exception:  # noqa: BLE001 — a lost log line must never become an error the visitor could notice
        log.exception("Click log insert failed")
    return done


def robots_txt(request):
    if settings.SITE_NOINDEX:
        body = "User-agent: *\nDisallow: /\n"
    else:
        base = settings.SITE_BASE_URL or request.build_absolute_uri("/").rstrip("/")
        body = f"User-agent: *\nDisallow: /admin/\nSitemap: {base}/sitemap.xml\n"
    return HttpResponse(body, content_type="text/plain")


def sitemap_xml(request):
    base = settings.SITE_BASE_URL or request.build_absolute_uri("/").rstrip("/")
    paths = ["/"]
    paths += [f"/products/{c.slug}/" for c in ProductCategory.objects.live()]
    paths += [f"/brands/{b.slug}/" for b in Brand.objects.all()]
    home = HomePage.objects.live().first()
    if home:  # every published page under the home page: services, about, FAQ, contact, privacy…
        paths += [f"/{p.slug}/" for p in home.get_children().live().order_by("path")]
    return render(request, "sitemap.xml", {"base": base, "paths": paths,
                                           "today": timezone.localdate()}, content_type="application/xml")


def health(request):
    return HttpResponse("ok", content_type="text/plain")


def server_error(request):
    """Branded 500 page in the visitor's language. It uses no database, no context
    processors and no static files, so it still renders when one of those is the fault."""
    lang = "ar" if request.path == "/ar" or request.path.startswith("/ar/") else "en"
    try:
        with translation.override(lang):
            html = render_to_string("500.html", {"lang": lang, "dir": "rtl" if lang == "ar" else "ltr",
                                                 "home_url": "/ar/" if lang == "ar" else "/"})
    except Exception:  # noqa: BLE001 — never let the error page itself fail
        log.exception("500 page failed to render")
        html = "<!doctype html><title>Error</title><h1>Server error</h1>"
    return HttpResponseServerError(html)


def styleguide(request):
    """Design system reference, for review on staging only (never on an indexed site)."""
    if not settings.SITE_NOINDEX:
        raise Http404
    return render(request, "styleguide.html", {"page_kind": "styleguide"})


def media(request, path):
    """Uploaded files.

    Pages only ever link to WebP renditions (media/images/), which carry no EXIF data. The uploaded
    originals may still hold camera data and a GPS position, so they are served to signed-in admin
    users only. Renditions get a short, explicit cache lifetime: a replaced or withdrawn photo cannot
    stay in a browser or proxy cache for longer than that.
    """
    from django.views.static import serve
    if path.startswith("original_images/"):
        if not (request.user.is_authenticated and request.user.has_perm("wagtailadmin.access_admin")):
            raise Http404
        response = serve(request, path, document_root=settings.MEDIA_ROOT)
        response["Cache-Control"] = "private, no-store"
        return response
    response = serve(request, path, document_root=settings.MEDIA_ROOT)
    response["Cache-Control"] = "public, max-age=3600"
    return response
