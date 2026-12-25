import datetime
import logging
import re
import zlib
from urllib.parse import urlsplit

from django.conf import settings
from django.db import connection, transaction
from django.http import Http404, HttpResponse, HttpResponseNotAllowed, HttpResponseServerError
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.utils import timezone, translation
from django.views.decorators.csrf import csrf_exempt

from catalog.models import Brand, ProductCategory
from . import indexing
from .clientip import client_ip
from .forms import LeadForm, hidden_fields, message as lead_message
from .i18n import strip_lang
from .leads import notify_after_commit, turnstile_passed
from .models import Attribution, ClickLog, DuplicateAttempt, HomePage, Lead, ServicePage

log = logging.getLogger(__name__)


# ---------------------------------------------------------------- quote form
def _safe_back(request):
    """The page the form was sent from, as a path on this site. Anything else becomes the home page."""
    ref = request.POST.get("source_page") or "/"
    parts = urlsplit(ref)
    path = parts.path if parts.path.startswith("/") and not parts.path.startswith("//") and not parts.netloc else "/"
    return path[:200]


def page_subject(path):
    """(page_product, page_brand) of a page of this site, looked up from its address in the database.
    Nothing the browser says about the page's product or brand is used."""
    base = strip_lang(path)
    match = re.match(r"^/products/([-\w]+)/$", base)
    if match:
        slug = match.group(1)
        return (slug, "") if ProductCategory.objects.live().filter(slug=slug).exists() else ("", "")
    match = re.match(r"^/brands/([-\w]+)/$", base)
    if match:
        slug = match.group(1)
        return ("", slug) if Brand.objects.filter(slug=slug).exists() else ("", "")
    match = re.match(r"^/([-\w]+)/$", base)
    if match:
        service = ServicePage.objects.live().filter(slug=match.group(1)).first()
        if service:
            return (service.form_value or service.slug, "")
    return ("", "")


LEAD_FLASH = "lead_form"
LEAD_EVENT = "lead_event"   # set when a lead was really saved; read once by the page shown next
_LOCK_IP, _LOCK_PHONE = 1330659657, 1330659664   # advisory lock namespaces of this application


def _flash(request, form=None, errors=()):
    """Keep what the visitor typed, and why it was refused, for the page they are sent back to."""
    values = {name: str(request.POST.get(name, ""))[:4000 if name == "notes" else 200] for name in LeadForm.VISIBLE}
    invalid, messages = [], list(errors)
    if form is not None:
        for name, field_errors in form.errors.items():
            invalid.append(name)
            messages += [m for m in field_errors if m not in messages]
    request.session[LEAD_FLASH] = {"values": values, "errors": messages, "invalid": invalid}


def _advisory_lock(cursor, namespace, text):
    """Held until the transaction ends: requests about the same phone, or from the same IP, run one at a time."""
    cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [namespace, zlib.crc32(text.encode()) - 2 ** 31])


def quote_submit(request):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    back = _safe_back(request)
    p = request.POST
    lang = "ar" if p.get("lang") == "ar" else "en"

    def answer(code):
        return redirect(f"{back}?sent={code}#contact")

    if p.get("website"):  # honeypot: bots fill every field. They are told it worked; nothing is saved.
        return answer("1")
    form = LeadForm(p, lang=lang)
    if not form.is_valid():
        _flash(request, form)
        return answer("0")
    ip = client_ip(request)
    if not turnstile_passed(p.get("cf-turnstile-response"), ip):
        _flash(request, errors=[lead_message("check", lang)])
        return answer("0")

    phone, now = form.cleaned_data["phone"], timezone.now()
    page_url = request.build_absolute_uri(back)[:500]
    user_agent = clean_text(request.headers.get("User-Agent"), 300)
    hour_ago = now - datetime.timedelta(hours=1)
    recent = now - datetime.timedelta(minutes=settings.LEAD_DUPLICATE_MINUTES)
    # The two rules below read and then write, so two requests arriving together could both pass.
    # The advisory locks make them wait for each other: always the IP first, then the phone.
    with transaction.atomic():
        with connection.cursor() as cursor:
            if ip:
                _advisory_lock(cursor, _LOCK_IP, ip)
            _advisory_lock(cursor, _LOCK_PHONE, phone)
        if ip and (Lead.objects.filter(ip=ip, created_at__gt=hour_ago).count()
                   + DuplicateAttempt.objects.filter(ip=ip, created_at__gt=hour_ago).count()) >= settings.LEAD_MAX_PER_IP_HOUR:
            log.warning("Quote form: hourly limit reached for one IP; request refused.")
            _flash(request, errors=[lead_message("limit", lang)])
            return answer("limit")
        earlier = Lead.objects.filter(phone=phone, created_at__gt=recent).order_by("-created_at").first()
        if earlier is not None:   # the IP plays no part here: UAE mobile carriers share addresses
            DuplicateAttempt.objects.create(lead=earlier, phone=phone, page_url=page_url, ip=ip,
                                            user_agent=user_agent, created_at=now)
            return answer("dup")
        page_product, page_brand = page_subject(back)
        lead = Lead.objects.create(
            **form.lead_fields(), **hidden_fields(p), language=lang, page_url=page_url,
            page_product=page_product, page_brand=page_brand, ip=ip, user_agent=user_agent, created_at=now)
        notify_after_commit(lead)
        # For the analytics event on the page shown next. Only what describes the page: nothing the visitor typed.
        request.session[LEAD_EVENT] = {"page_product": page_product, "page_brand": page_brand, "language": lang}
    return answer("1")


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
    return HttpResponse(indexing.robots_txt(request), content_type="text/plain")


def sitemap_xml(request):
    """Every public page in both languages, always under the canonical domain.

    Each entry is (path, lastmod). lastmod is the date the page was last published and is left out
    where no such date is recorded (brands keep none; the home page when it was never published)."""
    home = HomePage.objects.live().first()
    entries = [("/", home.last_published_at if home else None)]
    entries += [(f"/products/{c.slug}/", c.last_published_at) for c in ProductCategory.objects.live()]
    entries += [(f"/brands/{b.slug}/", None) for b in Brand.objects.all()]
    if home:  # every published page under the home page: services, about, FAQ, contact, privacy…
        entries += [(f"/{p.slug}/", p.last_published_at) for p in home.get_children().live().order_by("path")]
    # Albums sit a level deeper, under the gallery page, so they are not in the list above. Only
    # the ones a visitor can actually open and see something in: a draft, one behind a view
    # restriction, and one whose photographs have all been withdrawn are all left out, and the
    # feature flag keeps every album out until it is switched on.
    from .visibility import public_albums
    entries += [(album.url_path.replace(home.url_path, "/", 1), album.last_published_at)
                for album in public_albums().order_by("path")] if home else []
    return render(request, "sitemap.xml", {"base": settings.CANONICAL_BASE_URL, "entries": entries},
                  content_type="application/xml")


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
    """Design system reference, for review on staging only (never on an indexable host)."""
    if indexing.is_indexable(request):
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
