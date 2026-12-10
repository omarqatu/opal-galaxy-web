"""Google Analytics 4 (GA_MEASUREMENT_ID) and Cloudflare Web Analytics (CF_BEACON_TOKEN): on public pages
of an indexable host only, and the events they receive carry nothing the visitor typed."""
import os
import re
import subprocess
import sys

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings

from core.models import Lead

GA = "G-CXM0JSY3F4"
CF = "0123456789abcdef0123456789abcdef"
LIVE = ("opalgalaxy.ae", "www.opalgalaxy.ae")
STAGING = "new.opal-galaxy.com"
PAGES = ("/", "/ar/", "/products/vrf/", "/ar/brands/carrier/", "/maintenance/", "/duct-cleaning/", "/about/",
         "/ar/faq/", "/contact/", "/privacy/")
SETUP = f'<script src="/static/js/analytics.js" data-ga="{GA}"></script>'
LOADER = f'<script async src="https://www.googletagmanager.com/gtag/js?id={GA}"></script>'
BEACON = ('<script defer src="https://static.cloudflareinsights.com/beacon.min.js" '
          'data-cf-beacon=\'{"token": "' + CF + '"}\'></script>')
TRACES = ("googletagmanager", "analytics.js", "data-ga", "google-analytics", "cloudflareinsights", "data-cf-beacon")
ON = dict(GA_MEASUREMENT_ID=GA, CF_BEACON_TOKEN=CF, INDEXABLE_HOSTS=frozenset(LIVE),
          ALLOWED_HOSTS=[*LIVE, STAGING, "testserver"])


class AnyHost(frozenset):
    def __contains__(self, host):
        return True


def js(name):
    return (settings.BASE_DIR / "static/js" / name).read_text()


class TagPlacementTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def assert_clean(self, html, where=""):
        for text in TRACES:
            self.assertNotIn(text, html, f"{text} on {where}")

    @override_settings(**ON)
    def test_both_tags_are_on_every_public_page_of_an_indexable_host(self):
        for host in LIVE:
            for path in PAGES:
                with self.subTest(host=host, path=path):
                    response = self.client.get(path, HTTP_HOST=host)
                    self.assertEqual(response.status_code, 200)
                    html = response.content.decode()
                    head, body = html.split("</head>")
                    self.assertEqual((html.count(SETUP), html.count(LOADER), html.count(BEACON)), (1, 1, 1))
                    self.assertLess(head.index(SETUP), head.index(LOADER))        # gtag is defined before the library
                    self.assertTrue(body.rstrip().endswith(BEACON + "\n</body>\n</html>"))   # just before </body>
                    self.assertNotIn("gtag(", html)                               # no inline code: it is in the file

    @override_settings(**ON)
    def test_no_tag_on_a_host_that_is_not_indexable(self):
        for host in (STAGING, "testserver"):
            for path in (*PAGES, "/styleguide/"):
                response = self.client.get(path, HTTP_HOST=host)
                self.assertEqual(response.status_code, 200)
                self.assert_clean(response.content.decode(), f"{host}{path}")

    @override_settings(GA_MEASUREMENT_ID=GA, CF_BEACON_TOKEN=CF, INDEXABLE_HOSTS=frozenset())
    def test_no_tag_anywhere_while_no_host_is_indexable(self):
        for path in PAGES:
            self.assert_clean(self.client.get(path).content.decode(), path)

    @override_settings(**{**ON, "GA_MEASUREMENT_ID": "", "CF_BEACON_TOKEN": ""})
    def test_nothing_is_rendered_when_the_variables_are_unset(self):
        self.assertEqual((settings.GA_MEASUREMENT_ID, settings.CF_BEACON_TOKEN), ("", ""))
        for path in PAGES:
            self.assert_clean(self.client.get(path, HTTP_HOST=LIVE[0]).content.decode(), path)

    def test_each_tag_depends_only_on_its_own_variable(self):
        with override_settings(**{**ON, "CF_BEACON_TOKEN": ""}):
            html = self.client.get("/", HTTP_HOST=LIVE[0]).content.decode()
            self.assertIn(LOADER, html)
            self.assertNotIn("cloudflareinsights", html)
        with override_settings(**{**ON, "GA_MEASUREMENT_ID": ""}):
            html = self.client.get("/", HTTP_HOST=LIVE[0]).content.decode()
            self.assertIn(BEACON, html)
            self.assertNotIn("googletagmanager", html)
            self.assertNotIn("analytics.js", html)

    @override_settings(**ON)
    def test_error_pages_are_not_measured(self):
        for path in ("/no-such-page/", "/ar/no-such-page/", "/products/no-such-category/", "/styleguide/"):
            response = self.client.get(path, HTTP_HOST=LIVE[0])
            self.assertEqual(response.status_code, 404, path)
            self.assert_clean(response.content.decode(), path)
        self.assert_clean((settings.BASE_DIR / "templates/500.html").read_text(), "500.html")

    @override_settings(**ON)
    def test_admin_is_not_measured(self):
        self.client.force_login(get_user_model().objects.create_superuser("root", password="x"))
        for path in ("/admin/", "/admin/pages/", "/django-admin/", "/admin/login/"):
            response = self.client.get(path, HTTP_HOST=LIVE[0], follow=True)
            self.assert_clean(response.content.decode(), path)

    @override_settings(**ON)
    def test_drafts_are_not_measured(self):
        self.client.force_login(get_user_model().objects.create_superuser("root", password="x"))
        for path in ("/?draft=1", "/ar/?draft=1", "/brands/carrier/?draft=1", "/products/vrf/?draft=1"):
            html = self.client.get(path, HTTP_HOST=LIVE[0]).content.decode()
            self.assert_clean(html, path)
            if "brands" in path:
                self.assertIn("draft-banner", html)
        self.assertIn(LOADER, self.client.get("/brands/carrier/", HTTP_HOST=LIVE[0]).content.decode())  # public page is

    @override_settings(GA_MEASUREMENT_ID=GA, CF_BEACON_TOKEN=CF, INDEXABLE_HOSTS=AnyHost())
    def test_admin_previews_are_not_measured(self):
        from catalog.models import ProductCategory
        from core.models import HomePage
        for response in (HomePage.objects.get().make_preview_request(),
                         ProductCategory.objects.get(slug="vrf").make_preview_request(preview_mode="en")):
            self.assertEqual(response.status_code, 200)
            self.assert_clean(response.content.decode(), "preview")


@override_settings(**ON)
class EventTests(TestCase):
    """What Google Analytics is told. The events are sent by static/js/site.js from what the server prints."""
    PERSONAL = {"name": "Khalid Example", "phone": "0501234567", "notes": "Villa in Mirdif, call after five",
                "qty": "7", "ref_code": "OG-ABCD"}

    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def send(self, path, **extra):
        lang = "ar" if path.startswith("/ar/") else "en"
        return self.client.post("/quote/", {**self.PERSONAL, "source_page": path, "lang": lang, **extra},
                                HTTP_HOST=LIVE[0], REMOTE_ADDR="198.51.100.7")

    def notice(self, html):
        return re.search(r'<div class="notice ok"[^>]*>', html).group(0)

    def test_generate_lead_carries_only_the_page_and_the_language(self):
        for path, expected in (("/products/vrf/", ("vrf", "", "en")), ("/ar/brands/carrier/", ("", "carrier", "ar")),
                               ("/", ("", "", "en"))):
            with self.subTest(path=path):
                Lead.objects.all().delete()
                r = self.send(path)
                self.assertEqual(r["Location"], f"{path}?sent=1#contact")
                saved = Lead.objects.get()
                self.assertEqual((saved.page_product, saved.page_brand, saved.language), expected)
                html = self.client.get(f"{path}?sent=1", HTTP_HOST=LIVE[0]).content.decode()
                tag = self.notice(html)
                self.assertEqual(
                    tag, '<div class="notice ok" role="status" data-lead-event data-page-product="%s" '
                         'data-page-brand="%s" data-language="%s">' % expected)
                self.assertEqual(sorted(re.findall(r" (data-[a-z-]+)", tag)),
                                 ["data-language", "data-lead-event", "data-page-brand", "data-page-product"])
                for value in ("Khalid", "0501234567", "971501234567", "Mirdif", "OG-ABCD"):   # nowhere on the page
                    self.assertNotIn(value, html)
                self.assertEqual(sorted(self.client.session.get("lead_event", {})), [])       # used up
                again = self.client.get(f"{path}?sent=1", HTTP_HOST=LIVE[0]).content.decode()
                self.assertEqual(self.notice(again), '<div class="notice ok" role="status">')  # a reload reports nothing

    def test_what_is_kept_for_the_event_is_three_page_facts(self):
        self.send("/products/vrf/")
        self.assertEqual(self.client.session["lead_event"],
                         {"page_product": "vrf", "page_brand": "", "language": "en"})

    def test_no_event_without_a_saved_lead(self):
        plain = '<div class="notice ok" role="status">'
        self.assertEqual(self.notice(self.client.get("/?sent=1", HTTP_HOST=LIVE[0]).content.decode()), plain)  # typed URL
        self.send("/", website="https://spam.example")                                        # honeypot: fake success
        self.assertFalse(Lead.objects.exists())
        self.assertNotIn("lead_event", self.client.session)
        self.assertEqual(self.notice(self.client.get("/?sent=1", HTTP_HOST=LIVE[0]).content.decode()), plain)
        self.send("/")
        self.client.get("/?sent=1", HTTP_HOST=LIVE[0])
        r = self.send("/")                                                                    # the same request again
        self.assertEqual(r["Location"], "/?sent=dup#contact")
        self.assertNotIn("lead_event", self.client.session)
        self.assertNotIn("data-lead-event", self.client.get("/?sent=dup", HTTP_HOST=LIVE[0]).content.decode())
        r = self.send("/", phone="12")                                                        # refused
        self.assertEqual(r["Location"], "/?sent=0#contact")
        self.assertNotIn("lead_event", self.client.session)
        self.assertEqual(Lead.objects.count(), 1)

    def test_script_sends_the_three_events_with_fixed_parameters(self):
        src = js("site.js")
        calls = re.findall(r"track\(([^,]+), \{(.*?)\}\);", src, re.S)
        self.assertEqual(len(calls), 2)
        sent = {name.strip(): sorted(re.findall(r"(\w+):", re.sub(r"'[^']*'", "", params))) for name, params in calls}
        self.assertEqual(sent, {"'generate_lead'": ["language", "page_brand", "page_product"],
                                "wa ? 'whatsapp_click' : 'call_click'": ["page_path", "ref_code"]})
        self.assertIn("page_path: location.pathname", src)                 # the path only: no query string
        self.assertEqual(src.count("window.gtag("), 1)                     # every event goes through track()
        self.assertIn("typeof window.gtag === 'function'", src)            # and only where the tag is loaded
        for _, params in calls:
            self.assertFalse(re.search(r"\b(name|phone|notes|qty|FormData|value|search|href)\b", params), params)
        self.assertIn("logClick(wa ? 'whatsapp' : 'call');", src)          # the site's own click log is untouched

    def test_setup_script_sets_the_privacy_switches_and_a_clean_address(self):
        src = js("analytics.js")
        for line in ("window.gtag('set', 'ads_data_redaction', true);",
                     "allow_google_signals: false", "allow_ad_personalization_signals: false",
                     "page_location: cleanLocation()", "page_referrer: bare(document.referrer)",
                     "var KEEP = ['utm_source', 'utm_medium', 'utm_campaign', 'utm_term', 'utm_content', 'gclid'];"):
            self.assertIn(line, src)
        self.assertLess(src.index("ads_data_redaction"), src.index("window.gtag('config'"))   # set before config
        self.assertNotIn("location.href", src)
        self.assertNotIn("location.hash", src)
        self.assertNotIn(GA, src)                                          # the ID comes from the page, not the file


class SettingTests(TestCase):
    def read(self, name, value):
        clean = {k: v for k, v in os.environ.items() if k not in ("GA_MEASUREMENT_ID", "CF_BEACON_TOKEN")}
        out = subprocess.run(
            [sys.executable, "-c", "import django;from django.conf import settings;django.setup();"
                                   f"print(repr(settings.{name}))"],
            env={**clean, "DJANGO_SETTINGS_MODULE": "opal.settings", "SECRET_KEY": "x",
                 **({} if value is None else {name: value})},
            cwd=settings.BASE_DIR, capture_output=True, text=True, check=True)
        return out.stdout.strip().splitlines()[-1]

    def test_measurement_id_accepts_only_a_measurement_id(self):
        self.assertEqual(self.read("GA_MEASUREMENT_ID", None), "''")
        self.assertEqual(self.read("GA_MEASUREMENT_ID", f"  {GA} "), repr(GA))
        for bad in ("", "UA-12345-1", "GTM-ABC123", "g-cxm0jsy3f4", "G-ABC');alert(1);//", "G-ABC\"><script>", "G-"):
            self.assertEqual(self.read("GA_MEASUREMENT_ID", bad), "''", bad)

    def test_beacon_token_accepts_only_32_hex_characters(self):
        self.assertEqual(self.read("CF_BEACON_TOKEN", None), "''")
        self.assertEqual(self.read("CF_BEACON_TOKEN", f" {CF} "), repr(CF))
        for bad in ("", CF[:-1], CF + "0", CF.upper(), "x" * 32, CF[:-4] + "'}><"):
            self.assertEqual(self.read("CF_BEACON_TOKEN", bad), "''", bad)

    def test_documented(self):
        env, readme = (settings.BASE_DIR / ".env.example").read_text(), (settings.BASE_DIR / "README.md").read_text()
        for name in ("GA_MEASUREMENT_ID", "CF_BEACON_TOKEN"):
            self.assertIn(f"{name}=\n", env)
            self.assertIn(f"`{name}`", readme)
