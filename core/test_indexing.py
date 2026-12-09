"""Search-engine indexing depends on the request host (INDEXABLE_HOSTS): robots.txt, X-Robots-Tag, meta robots."""
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase, override_settings

LIVE = ("opalgalaxy.ae", "www.opalgalaxy.ae")
STAGING = "new.opal-galaxy.com"
PAGES = ("/", "/ar/", "/products/vrf/", "/ar/brands/carrier/", "/maintenance/", "/ar/contact/", "/privacy/")
NOINDEX_META = '<meta name="robots" content="noindex, nofollow">'
INDEX_META = '<meta name="robots" content="index, follow">'
CANONICAL = "https://opalgalaxy.ae"


def robots_metas(html):
    return re.findall(r'<meta name="robots"[^>]*>', html)


@override_settings(INDEXABLE_HOSTS=frozenset(LIVE), ALLOWED_HOSTS=[*LIVE, STAGING, "testserver", "opal-galaxy.com"])
class IndexingByHostTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    # ---- indexable host
    def test_indexable_host_robots_txt_allows_crawling_except_private_paths(self):
        for host in LIVE:
            r = self.client.get("/robots.txt", HTTP_HOST=host)
            self.assertEqual(r["Content-Type"], "text/plain")
            lines = r.content.decode().splitlines()
            self.assertEqual(lines[0], "User-agent: *")
            self.assertNotIn("Disallow: /", lines)                       # the site is not closed
            for path in ("/admin/", "/django-admin/", "/documents/", "/quote/", "/api/", "/styleguide/"):
                self.assertIn(f"Disallow: {path}", lines)
            self.assertIn("Sitemap: https://opalgalaxy.ae/sitemap.xml", lines)   # the same for www
            self.assertNotIn("X-Robots-Tag", r.headers)
        self.assertFalse([l for l in lines if l.startswith("Disallow: /media") or l.startswith("Disallow: /static")])

    def test_indexable_host_has_no_header_and_meta_index_follow(self):
        for host in LIVE:
            for path in PAGES:
                with self.subTest(host=host, path=path):
                    r = self.client.get(path, HTTP_HOST=host)
                    self.assertEqual(r.status_code, 200)
                    self.assertNotIn("X-Robots-Tag", r.headers)
                    self.assertEqual(robots_metas(r.content.decode()), [INDEX_META])

    # ---- any other host
    def test_other_hosts_keep_all_three_noindex_layers(self):
        for host in (STAGING, "testserver", "opal-galaxy.com"):
            r = self.client.get("/robots.txt", HTTP_HOST=host)
            self.assertEqual(r.content.decode(), "User-agent: *\nDisallow: /\n")
            self.assertEqual(r["X-Robots-Tag"], "noindex, nofollow")
            for path in PAGES:
                with self.subTest(host=host, path=path):
                    r = self.client.get(path, HTTP_HOST=host)
                    self.assertEqual(r["X-Robots-Tag"], "noindex, nofollow")
                    self.assertEqual(robots_metas(r.content.decode()), [NOINDEX_META])
            for path in ("/sitemap.xml", "/health", "/no-such-page/", "/admin/login/"):
                self.assertEqual(self.client.get(path, HTTP_HOST=host)["X-Robots-Tag"], "noindex, nofollow", path)

    @override_settings(INDEXABLE_HOSTS=frozenset())
    def test_nothing_is_indexable_when_the_list_is_empty(self):
        for host in (*LIVE, STAGING):
            self.assertEqual(self.client.get("/robots.txt", HTTP_HOST=host).content.decode(), "User-agent: *\nDisallow: /\n")
            r = self.client.get("/", HTTP_HOST=host)
            self.assertEqual(r["X-Robots-Tag"], "noindex, nofollow")
            self.assertEqual(robots_metas(r.content.decode()), [NOINDEX_META])

    def test_host_is_matched_exactly_whatever_its_case_or_port(self):
        for host in ("OpalGalaxy.AE", "opalgalaxy.ae:443", "WWW.opalgalaxy.ae:8000"):
            with override_settings(ALLOWED_HOSTS=["*"]):
                self.assertNotIn("X-Robots-Tag", self.client.get("/", HTTP_HOST=host).headers, host)
        for host in ("evil-opalgalaxy.ae", "opalgalaxy.ae.evil.example", "staging.opalgalaxy.ae", "opalgalaxy.com"):
            with override_settings(ALLOWED_HOSTS=["*"]):
                r = self.client.get("/", HTTP_HOST=host)
                self.assertEqual(r["X-Robots-Tag"], "noindex, nofollow", host)
                self.assertEqual(robots_metas(r.content.decode()), [NOINDEX_META])

    def test_a_forwarded_host_header_cannot_make_a_host_indexable(self):
        r = self.client.get("/", HTTP_HOST=STAGING, HTTP_X_FORWARDED_HOST="opalgalaxy.ae")
        self.assertEqual(r["X-Robots-Tag"], "noindex, nofollow")
        self.assertEqual(robots_metas(r.content.decode()), [NOINDEX_META])

    def test_error_and_draft_pages_are_never_indexable(self):
        missing = self.client.get("/no-such-page/", HTTP_HOST="opalgalaxy.ae")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(robots_metas(missing.content.decode()), [NOINDEX_META])
        self.assertEqual(self.client.get("/styleguide/", HTTP_HOST="opalgalaxy.ae").status_code, 404)
        self.assertEqual(self.client.get("/styleguide/", HTTP_HOST=STAGING).status_code, 200)

    # ---- canonical and sitemap
    def test_canonical_and_hreflang_always_name_the_public_domain(self):
        for host in (*LIVE, STAGING, "testserver"):
            for path, en, ar in (("/", "/", "/ar/"), ("/ar/products/vrf/", "/products/vrf/", "/ar/products/vrf/"),
                                 ("/brands/carrier/", "/brands/carrier/", "/ar/brands/carrier/")):
                with self.subTest(host=host, path=path):
                    html = self.client.get(path, HTTP_HOST=host, secure=(host != "testserver")).content.decode()
                    self.assertIn(f'<link rel="canonical" href="{CANONICAL}{path}">', html)
                    self.assertIn(f'<link rel="alternate" hreflang="en" href="{CANONICAL}{en}">', html)
                    self.assertIn(f'<link rel="alternate" hreflang="ar" href="{CANONICAL}{ar}">', html)
                    self.assertIn(f'<link rel="alternate" hreflang="x-default" href="{CANONICAL}{en}">', html)
                    head = html.split("</head>")[0]
                    self.assertNotIn(STAGING, head)
                    self.assertNotIn("www.opalgalaxy.ae", head)

    def test_sitemap_lists_every_page_in_both_languages_under_the_public_domain(self):
        ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9", "x": "http://www.w3.org/1999/xhtml"}
        bodies = set()
        for host in (*LIVE, STAGING):
            r = self.client.get("/sitemap.xml", HTTP_HOST=host)
            self.assertEqual(r["Content-Type"], "application/xml")
            bodies.add(r.content)
        self.assertEqual(len(bodies), 1)                                  # the same document on every host
        root = ET.fromstring(bodies.pop())
        urls = root.findall("s:url", ns)
        locs = [u.find("s:loc", ns).text for u in urls]
        self.assertTrue(all(loc.startswith(CANONICAL + "/") for loc in locs))
        self.assertEqual(len(locs), len(set(locs)))
        for path in ("/", "/products/vrf/", "/brands/carrier/", "/maintenance/", "/duct-cleaning/", "/about/", "/faq/",
                     "/contact/", "/privacy/"):
            self.assertIn(CANONICAL + path, locs)
            self.assertIn(CANONICAL + "/ar" + path, locs)
        for private in ("admin", "styleguide", "quote", "api"):
            self.assertFalse([loc for loc in locs if f"/{private}" in loc])
        for url in urls:                                                  # each entry names both languages
            loc = url.find("s:loc", ns).text
            en = loc.replace(CANONICAL + "/ar/", CANONICAL + "/")
            ar = en.replace(CANONICAL + "/", CANONICAL + "/ar/", 1)
            links = {l.get("hreflang"): l.get("href") for l in url.findall("x:link", ns)}
            self.assertEqual(links, {"en": en, "ar": ar, "x-default": en})


class SettingTests(TestCase):
    def read(self, **env):
        clean = {k: v for k, v in os.environ.items() if k not in ("INDEXABLE_HOSTS", "CANONICAL_BASE_URL", "SITE_NOINDEX")}
        out = subprocess.run(
            [sys.executable, "-c", "import django;from django.conf import settings;django.setup();"
                                   "print(sorted(settings.INDEXABLE_HOSTS), settings.CANONICAL_BASE_URL)"],
            env={**clean, "DJANGO_SETTINGS_MODULE": "opal.settings", "SECRET_KEY": "x", **env},
            cwd=settings.BASE_DIR, capture_output=True, text=True, check=True)
        return out.stdout.strip().splitlines()[-1]

    def test_unset_means_nothing_indexable_and_the_old_switch_is_ignored(self):
        self.assertEqual(self.read(), "[] https://opalgalaxy.ae")
        self.assertEqual(self.read(INDEXABLE_HOSTS=""), "[] https://opalgalaxy.ae")
        self.assertEqual(self.read(SITE_NOINDEX="0"), "[] https://opalgalaxy.ae")      # cannot open the site any more
        self.assertFalse(hasattr(settings, "SITE_NOINDEX"))

    def test_list_is_comma_separated_trimmed_and_lower_case(self):
        self.assertEqual(self.read(INDEXABLE_HOSTS=" opalgalaxy.ae , WWW.OpalGalaxy.ae,, "),
                         "['opalgalaxy.ae', 'www.opalgalaxy.ae'] https://opalgalaxy.ae")

    def test_documented(self):
        example = (settings.BASE_DIR / ".env.example").read_text()
        readme = (settings.BASE_DIR / "README.md").read_text()
        self.assertIn("INDEXABLE_HOSTS=\n", example)                     # empty in the example: fails closed
        self.assertNotIn("SITE_NOINDEX", example)
        for text in ("INDEXABLE_HOSTS", "opalgalaxy.ae,www.opalgalaxy.ae", "CANONICAL_BASE_URL"):
            self.assertIn(text, readme)
