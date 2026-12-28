"""Opal Galaxy site settings. Everything environment-specific comes from env vars."""
import ipaddress
import os
import re
import sys
from pathlib import Path
import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR / "data"))
try:  # SQLite cannot create its parent folder; make sure it exists (build, first boot, tests)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass

def env_bool(name, default=False):
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")

DEBUG = env_bool("DEBUG", False)
SECRET_KEY = os.environ.get("SECRET_KEY") or ("dev-only-insecure-key" if DEBUG else None)
if not SECRET_KEY:
    raise RuntimeError("SECRET_KEY must be set when DEBUG is off")

ALLOWED_HOSTS = [h.strip() for h in os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]
CSRF_TRUSTED_ORIGINS = [o.strip() for o in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()]

# Search engines may index a request only when its host is listed here (comma-separated, no scheme).
# Unset means nothing is indexable: staging and previews stay out until a host is named. See core/indexing.py.
INDEXABLE_HOSTS = frozenset(h.strip().lower().rstrip(".") for h in os.environ.get("INDEXABLE_HOSTS", "").split(",")
                            if h.strip())
# Canonical, hreflang and sitemap URLs always name the public domain, whichever host served the request.
CANONICAL_BASE_URL = (os.environ.get("CANONICAL_BASE_URL") or "https://opalgalaxy.ae").rstrip("/")
# Analytics, printed only on public pages of a host in INDEXABLE_HOSTS (see core/context_processors.py).
# Google Analytics 4 measurement ID, e.g. G-XXXXXXXXXX. Unset or malformed: no tag on any page.
GA_MEASUREMENT_ID = os.environ.get("GA_MEASUREMENT_ID", "").strip()
if not re.fullmatch(r"G-[A-Z0-9]{4,20}", GA_MEASUREMENT_ID):
    GA_MEASUREMENT_ID = ""
# Cloudflare Web Analytics beacon token (32 hex characters). Unset or malformed: no beacon on any page.
CF_BEACON_TOKEN = os.environ.get("CF_BEACON_TOKEN", "").strip()
if not re.fullmatch(r"[0-9a-f]{32}", CF_BEACON_TOKEN):
    CF_BEACON_TOKEN = ""
# This deployment's own address: links in admin emails and the click log's same-origin check.
SITE_BASE_URL = os.environ.get("SITE_BASE_URL", "").rstrip("/")
# Leads are POSTed to n8n, signed with the shared secret (HMAC-SHA256). Both must be set for anything to be sent.
N8N_LEAD_WEBHOOK_URL = os.environ.get("N8N_LEAD_WEBHOOK_URL", "")
N8N_WEBHOOK_SECRET = os.environ.get("N8N_WEBHOOK_SECRET", "")
# Quote form limits.
LEAD_MAX_PER_IP_HOUR = int(os.environ.get("LEAD_MAX_PER_IP_HOUR", "5"))
LEAD_DUPLICATE_MINUTES = 60
# Cloudflare Turnstile on the quote form. Without both keys every request is refused (fails closed).
# The bypass exists for local work and automated tests only: it is ignored unless DEBUG is on.
TURNSTILE_SITE_KEY = os.environ.get("TURNSTILE_SITE_KEY", "")
TURNSTILE_SECRET_KEY = os.environ.get("TURNSTILE_SECRET_KEY", "")
TURNSTILE_BYPASS = DEBUG and env_bool("TURNSTILE_BYPASS", "test" in sys.argv)

# Click log (WhatsApp and call buttons): how many clicks one IP may log per hour. Beyond it they are dropped.
CLICK_LOG_MAX_PER_IP_HOUR = int(os.environ.get("CLICK_LOG_MAX_PER_IP_HOUR", "30"))
# Our own reverse proxies (Coolify's Traefik reaches gunicorn over a private Docker network).
# Only a request from one of these may name the address it received the connection from; see core/clientip.py.
TRUSTED_PROXY_NETS = tuple(
    ipaddress.ip_network(n.strip()) for n in os.environ.get(
        "TRUSTED_PROXY_IPS", "127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fc00::/7").split(",")
    if n.strip())

INSTALLED_APPS = [
    "core",
    "catalog",
    "sitemcp",
    "sitecontent",
    "wagtail.contrib.forms",
    "wagtail.contrib.redirects",
    "wagtail.contrib.settings",
    "wagtail.contrib.routable_page",
    "wagtail.embeds",
    "wagtail.sites",
    "wagtail.users",
    "wagtail.snippets",
    "wagtail.documents",
    "wagtail.images",
    "wagtail.search",
    "wagtail.admin",
    "wagtail",
    "modelcluster",
    "taggit",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "core.middleware.DraftAccessMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "wagtail.contrib.redirects.middleware.RedirectMiddleware",
    "core.middleware.RobotsHeaderMiddleware",
    # Last, so every other middleware's process_view has run (see the class docstring).
    "sitecontent.middleware.ContentMcpAdminMiddleware",
]

ROOT_URLCONF = "opal.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.debug",
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
        "wagtail.contrib.settings.context_processors.settings",
        "core.context_processors.site_context",
    ]},
}]
WSGI_APPLICATION = "opal.wsgi.application"

DATABASES = {"default": dj_database_url.config(
    default=f"sqlite:///{DATA_DIR / 'db.sqlite3'}", conn_max_age=600)}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]

# English is the default (no prefix); Arabic lives under /ar/.
LANGUAGE_CODE = "en"
LANGUAGES = [("en", "English"), ("ar", "العربية")]
USE_I18N = True
LOCALE_PATHS = [BASE_DIR / "locale"]  # fixed interface labels; editorial copy lives in Wagtail
TIME_ZONE = "Asia/Dubai"
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
if "test" in sys.argv:  # tests run without collectstatic
    STORAGES["staticfiles"] = {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}
MEDIA_URL = "/media/"
MEDIA_ROOT = Path(os.environ.get("MEDIA_ROOT", DATA_DIR / "media"))

WAGTAIL_SITE_NAME = "Opal Galaxy"
WAGTAILADMIN_BASE_URL = SITE_BASE_URL or "http://localhost:8000"
WAGTAIL_I18N_ENABLED = False
WAGTAILIMAGES_FORMAT_CONVERSIONS = {"jpeg": "webp", "png": "webp"}
# Wagtail's own extension point for the image form. core.image_protection refuses to replace the
# file of an image that is on the public gallery unless the user may approve photographs for
# publication -- otherwise the bytes behind a published photograph could be swapped without
# anyone approving the new one. Nothing else about the form changes; see that module for the
# full assessment of which paths reach the file.
WAGTAILIMAGES_IMAGE_FORM_BASE = "core.image_protection.ProtectedImageForm"

# ---------------------------------------------------------------- AI-assisted gallery metadata
# Which provider suggests bilingual metadata for uploaded photographs. "mock" writes clearly
# labelled placeholder text with no network call, so staging work is never blocked on API access.
OPAL_AI_PROVIDER = os.environ.get("OPAL_AI_PROVIDER", "mock")
OPAL_AI_MODEL = os.environ.get("OPAL_AI_MODEL", "")
# Sending Opal's photographs to a third party needs Opal's written approval. Until this is on, the
# Gemini provider refuses to run; it is deliberately not something a default can turn on.
OPAL_AI_EXTERNAL_PROCESSING = env_bool("OPAL_AI_EXTERNAL_PROCESSING", False)

# ---------------------------------------------------------------- MCP gallery phase 2
# Handing a private, unpublished photograph to an MCP client means handing it to whatever model
# that client runs. That is external processing by any honest reading, so it sits behind its own
# switch rather than inside OPAL_AI_EXTERNAL_PROCESSING: Opal may want Gemini and not Claude, or
# Claude and not Gemini, and one flag could not express that.
OPAL_MCP_IMAGE_PREVIEW_ENABLED = env_bool("OPAL_MCP_IMAGE_PREVIEW_ENABLED", False)
# Publication through MCP. Off by default: it is the one tool whose effect a visitor can see.
# The browser review page publishes regardless of this flag and always has.
OPAL_MCP_PUBLICATION_ENABLED = env_bool("OPAL_MCP_PUBLICATION_ENABLED", False)
# How long a prepared publication request stays usable. A prepared *unpublication* uses the same
# number: "how long may a prepared decision sit before it goes stale" is one question, and two
# settings for it would drift apart and be documented separately and wrongly.
OPAL_MCP_PUBLICATION_REQUEST_MINUTES = int(os.environ.get("OPAL_MCP_PUBLICATION_REQUEST_MINUTES", "10"))
# Taking published photographs back off the gallery through MCP. Its own switch, independent of
# publication: letting an assistant put photographs up is not the same decision as letting it take
# them down, and a site may well want one without the other. Off by default. With it off, browsing
# and previewing the published gallery still work and publication is untouched; only the two
# unpublication tools refuse. The Wagtail admin can always untick "Approved for publication",
# whatever this says.
OPAL_MCP_UNPUBLICATION_ENABLED = env_bool("OPAL_MCP_UNPUBLICATION_ENABLED", False)

# ---------------------------------------------------------------- MCP attachment upload (experimental)
# Let an MCP client hand the server a photograph the person attached to the conversation, instead
# of the person opening the upload page. Experimental: the mechanism is ChatGPT's documented
# openai/fileParams, and whether a custom connector added by URL receives the file at all is not
# documented either way. Off by default; see docs/mcp-direct-attachments.md.
OPAL_MCP_ATTACHMENT_UPLOAD_ENABLED = env_bool("OPAL_MCP_ATTACHMENT_UPLOAD_ENABLED", False)
# The exact hosts a client may hand the server a download URL on, comma separated. A leading dot
# allows subdomains (".files.example.com"). Empty means no URL is accepted at all, which is the
# default: the host ChatGPT uses is not documented, and a guess in the code would read as fact.
OPAL_MCP_ATTACHMENT_HOSTS = os.environ.get("OPAL_MCP_ATTACHMENT_HOSTS", "")

# ---------------------------------------------------------------- gallery albums (P2)
# Albums: a group of field photographs under one title, with a public address of its own. Off by
# default and off until every part of the feature has passed acceptance -- with it off there are
# no public albums at all, and the gallery page, the home page, the sitemap and the MCP tools
# answer exactly as they did before albums existed. Drafts can still be built in the admin.
OPAL_GALLERY_ALBUMS_ENABLED = env_bool("OPAL_GALLERY_ALBUMS_ENABLED", False)

# ---------------------------------------------------------------- MCP album management (P3)
# Conversational album management over MCP: listing, creating and editing draft albums, placing
# photographs in them, and -- each behind its own existing flag and its own consent box --
# publishing and unpublishing them. Off by default. With it off, the album tools are not listed
# and refuse if called, the consent page offers no album box, and every photograph tool behaves
# exactly as it did before. Turning it on grants nothing by itself: album scopes are consent-only,
# so no existing connector gains a capability until a person authorises it again.
OPAL_MCP_ALBUMS_ENABLED = env_bool("OPAL_MCP_ALBUMS_ENABLED", False)

# ---------------------------------------------------------------- Content MCP
# AI-assisted management of existing website content over the same MCP server: catalogue rows,
# page texts, FAQs, working hours, sources, audits, bulk publication and restoration
# (docs/content-mcp.md). Off by default. With it off, no content tool is listed or callable, the
# consent page offers no content box, and every gallery and album tool behaves exactly as before.
# Turning it on grants nothing by itself: content scopes are consent-only and every action also
# needs the account's own Django and Wagtail permissions.
OPAL_MCP_CONTENT_ENABLED = env_bool("OPAL_MCP_CONTENT_ENABLED", False)
# Words that must never be published through Content MCP (for example the founder's name, which
# never appears on the site). Comma separated, matched case-insensitively. Set in the
# environment, not in the repository, so the name itself is never committed.
OPAL_CONTENT_FORBIDDEN_TERMS = [t.strip() for t in os.environ.get(
    "OPAL_CONTENT_FORBIDDEN_TERMS", "").split(",") if t.strip()]
# The publishing policy. Only "bulk_publishing" (Policy 2) is operational; anything else -- the
# reserved "manual_review" and "autonomous_publishing", or a typo -- refuses every publication.
OPAL_CONTENT_PUBLISHING_POLICY = os.environ.get("OPAL_CONTENT_PUBLISHING_POLICY",
                                                "bulk_publishing")
# Catalogue expansion (docs/content-mcp-catalogue-expansion.md): proposing and publishing NEW
# brand x category relationships (Supply rows) between an existing brand and an existing, live
# product category. Off by default, and effective only together with OPAL_MCP_CONTENT_ENABLED.
# With it off, opal_content_add_supply is neither listed nor callable, no creation proposal is
# accepted, creations are excluded from preparations and a prepared creation is refused at
# execution. Read-only matrix discovery stays available under content:read. Turning it on grants
# nothing by itself: it also needs the consent-only content:expand scope and the
# sitecontent.expand_catalogue permission.
OPAL_MCP_CATALOGUE_EXPANSION_ENABLED = env_bool("OPAL_MCP_CATALOGUE_EXPANSION_ENABLED", False)

# The commit this image was built from, set by the Dockerfile at build time. Empty in a checkout
# that was never built into an image, which is the honest answer there.
OPAL_BUILD_SHA = os.environ.get("OPAL_BUILD_SHA", "")

DATA_UPLOAD_MAX_NUMBER_FIELDS = 10000

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "SAMEORIGIN"
if not DEBUG:
    SESSION_COOKIE_SECURE = env_bool("SECURE_COOKIES", True)
    CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE

LOGGING = {
    "version": 1, "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL", "INFO")},
}
