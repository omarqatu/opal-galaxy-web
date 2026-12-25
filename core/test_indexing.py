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


class AnyHost(frozenset):
    """INDEXABLE_HOSTS that lists every host: the most permissive case there can be."""
    def __contains__(self, host):
        return True


@override_settings(INDEXABLE_HOSTS=frozenset(LIVE), ALLOWED_HOSTS=[*LIVE, STAGING, "testserver"])
class DraftAndPreviewTests(TestCase):
    """?draft=1 is for signed-in Wagtail users only, and no draft or preview response is ever indexable."""
    URLS = ("/brands/carrier/?draft=1", "/ar/brands/carrier/?draft=1", "/products/vrf/?draft=1",
            "/brands/midea/?draft=1")                                     # the last one has no draft copy at all

    @classmethod
    def setUpTestData(cls):
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Group
        call_command("seed_site", verbosity=0)
        User = get_user_model()
        cls.visitor = User.objects.create_user("visitor", password="x")               # signed in, no admin access
        cls.editor = User.objects.create_user("editor", password="x")
        cls.editor.groups.add(Group.objects.get(name="Editors"))                      # can open the Wagtail admin
        cls.root = User.objects.create_superuser("root", password="x")

    def test_draft_is_a_404_without_a_wagtail_admin_session(self):
        from catalog import preview
        draft = preview.DEMO[("brand", "carrier")]["intro"]["en"]
        for host in ("opalgalaxy.ae", STAGING):
            for user in (None, self.visitor):
                self.client.logout()
                if user:
                    self.client.force_login(user)
                for url in self.URLS:
                    with self.subTest(host=host, user=user, url=url):
                        r = self.client.get(url, HTTP_HOST=host)
                        self.assertEqual(r.status_code, 404)
                        self.assertNotIn(draft, r.content.decode())
                        self.assertNotIn("draft-banner", r.content.decode())
                        self.assertEqual(robots_metas(r.content.decode()), [NOINDEX_META])
        self.client.logout()
        with override_settings(DEBUG=True):                               # local development is no exception
            self.assertEqual(self.client.get(self.URLS[0], HTTP_HOST=STAGING).status_code, 404)
        # the same pages without ?draft=1 still work
        self.assertEqual(self.client.get("/brands/carrier/", HTTP_HOST="opalgalaxy.ae").status_code, 200)
        self.assertEqual(self.client.get("/brands/carrier/?draft=0", HTTP_HOST="opalgalaxy.ae").status_code, 200)

    def test_draft_for_a_wagtail_user_is_noindex_on_every_host(self):
        from catalog import preview
        draft = preview.DEMO[("brand", "carrier")]["intro"]["en"]
        for user in (self.editor, self.root):
            self.client.force_login(user)
            for host in (*LIVE, STAGING):
                with self.subTest(user=user.username, host=host):
                    r = self.client.get("/brands/carrier/?draft=1", HTTP_HOST=host)
                    self.assertContains(r, draft)
                    self.assertEqual(robots_metas(r.content.decode()), [NOINDEX_META])
                    self.assertEqual(r["X-Robots-Tag"], "noindex, nofollow")
                    self.assertEqual(r["Cache-Control"], "private, no-store")
            # the same user on the same indexable host, without the draft: indexable again
            r = self.client.get("/brands/carrier/", HTTP_HOST="opalgalaxy.ae")
            self.assertEqual(robots_metas(r.content.decode()), [INDEX_META])
            self.assertNotIn("X-Robots-Tag", r.headers)
            # a page with no draft copy: the normal page, and so indexable
            r = self.client.get("/brands/midea/?draft=1", HTTP_HOST="opalgalaxy.ae")
            self.assertNotContains(r, "draft-banner")
            self.assertEqual(robots_metas(r.content.decode()), [INDEX_META])

    @override_settings(INDEXABLE_HOSTS=AnyHost())
    def test_admin_previews_are_noindex_even_where_every_host_is_indexable(self):
        from catalog.models import ProductCategory
        from core.models import ContentPage, HomePage, ServicePage
        self.assertEqual(robots_metas(self.client.get("/").content.decode()), [INDEX_META])     # the control
        previews = [HomePage.objects.get().make_preview_request(),
                    ServicePage.objects.first().make_preview_request(),
                    ContentPage.objects.get(slug="about").make_preview_request(),
                    ProductCategory.objects.get(slug="vrf").make_preview_request(preview_mode="en"),
                    ProductCategory.objects.get(slug="vrf").make_preview_request(preview_mode="ar")]
        for response in previews:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(robots_metas(response.content.decode()), [NOINDEX_META])


@override_settings(ALLOWED_HOSTS=[*LIVE, STAGING, "testserver"])
class SitemapLastmodTests(TestCase):
    NS = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}

    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def lastmods(self):
        import datetime
        root = ET.fromstring(self.client.get("/sitemap.xml").content)
        found = {}
        for url in root.findall("s:url", self.NS):
            value = url.find("s:lastmod", self.NS)
            found[url.find("s:loc", self.NS).text.removeprefix(CANONICAL)] = None if value is None else value.text
            if value is not None:
                datetime.date.fromisoformat(value.text)                   # a plain W3C date
        return found

    def test_lastmod_is_the_real_publication_date_of_each_page(self):
        import datetime
        from catalog.models import ProductCategory
        from core.models import ContentPage, HomePage, ServicePage
        tz = datetime.timezone.utc
        HomePage.objects.update(last_published_at=datetime.datetime(2026, 3, 4, 9, 0, tzinfo=tz))
        ServicePage.objects.filter(slug="maintenance").update(last_published_at=datetime.datetime(2026, 5, 6, 9, 0, tzinfo=tz))
        ContentPage.objects.filter(slug="about").update(last_published_at=datetime.datetime(2025, 12, 31, 22, 30, tzinfo=tz))
        ProductCategory.objects.filter(slug="vrf").update(last_published_at=datetime.datetime(2026, 7, 8, 9, 0, tzinfo=tz))
        found = self.lastmods()
        self.assertEqual((found["/"], found["/ar/"]), ("2026-03-04", "2026-03-04"))
        self.assertEqual((found["/maintenance/"], found["/ar/maintenance/"]), ("2026-05-06", "2026-05-06"))
        self.assertEqual(found["/products/vrf/"], "2026-07-08")
        self.assertEqual(found["/about/"], "2026-01-01")                  # Dubai time, like every date on the site
        today = datetime.date.today().isoformat()
        self.assertNotIn(today, [found[p] for p in ("/", "/maintenance/", "/products/vrf/", "/about/")])

    def test_lastmod_follows_a_new_publication_not_the_calendar(self):
        import datetime
        from core.models import ContentPage
        from django.utils import timezone
        ContentPage.objects.update(last_published_at=datetime.datetime(2026, 1, 15, 9, 0, tzinfo=datetime.timezone.utc))
        self.assertEqual(self.lastmods()["/faq/"], "2026-01-15")
        self.assertEqual(self.lastmods()["/faq/"], "2026-01-15")          # asking again changes nothing
        page = ContentPage.objects.get(slug="faq")
        page.save_revision().publish()
        self.assertEqual(self.lastmods()["/faq/"], timezone.localdate().isoformat())
        self.assertEqual(self.lastmods()["/contact/"], "2026-01-15")      # other pages keep their own date

    def test_urls_without_a_reliable_date_have_no_lastmod(self):
        from catalog.models import Brand, ProductCategory
        from core.models import ContentPage, HomePage
        from django.utils import timezone
        ProductCategory.objects.filter(slug="vrf").update(last_published_at=None)
        ContentPage.objects.filter(slug="privacy").update(last_published_at=None)
        found = self.lastmods()
        for brand in Brand.objects.all():                                 # brands record no date at all
            self.assertIsNone(found[f"/brands/{brand.slug}/"])
            self.assertIsNone(found[f"/ar/brands/{brand.slug}/"])
        for path in ("/products/vrf/", "/ar/products/vrf/", "/privacy/", "/ar/privacy/"):
            self.assertIsNone(found[path])
        self.assertIsNone(found["/products/wall/"])                      # seeded, never published from the admin
        self.assertIsNotNone(found["/about/"])
        ProductCategory.objects.get(slug="wall").save_revision().publish()
        self.assertEqual(self.lastmods()["/products/wall/"], timezone.localdate().isoformat())
        HomePage.objects.update(last_published_at=None)
        self.assertIsNone(self.lastmods()["/"])
        self.assertIn("/brands/carrier/", found)                          # still listed, only without a date


@override_settings(INDEXABLE_HOSTS=frozenset(LIVE), ALLOWED_HOSTS=[*LIVE, STAGING, "testserver"])
@override_settings(OPAL_GALLERY_ALBUMS_ENABLED=True)
class DraftOnEveryRouteTests(TestCase):
    """?draft=1 from anyone without a Wagtail admin session is a 404 on every route and page type."""

    @classmethod
    def setUpTestData(cls):
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Group
        from core.models import ContentPage, HomePage
        call_command("seed_site", verbosity=0)
        gallery = ContentPage(title="Gallery", slug="gallery", kind="gallery", title_en="Field gallery",
                              title_ar="معرض الصور الميدانية", live=False)
        HomePage.objects.get().add_child(instance=gallery)
        gallery.save_revision().publish()
        # An album too, so these rules are proven for every page model rather than most of them.
        # It needs a photograph a visitor may see, or it would not be publishable.
        from core.models import GalleryAlbumItem, GalleryAlbumPage
        from core.test_visibility import photo
        album = GalleryAlbumPage(title="Crane operations", title_en="Crane operations",
                                 title_ar="عمليات الرافعة", live=False)
        gallery.add_child(instance=album)
        album.items.add(GalleryAlbumItem(
            photo=photo(approved_for_publication=True, show_in_feed=False), sort_order=0))
        album.save()
        album.save_revision().publish()
        User = get_user_model()
        cls.visitor = User.objects.create_user("visitor", password="x")               # signed in, no admin access
        cls.editor = User.objects.create_user("editor", password="x")
        cls.editor.groups.add(Group.objects.get(name="Editors"))

    def routes(self):
        """Every public URL pattern and every page of every page type, read from the site itself."""
        from wagtail.models import Page, get_page_models
        from catalog.models import Brand, ProductCategory
        from core.models import CONTENT_KINDS, ContentPage, HomePage
        home = HomePage.objects.get()
        children = [p.specific for p in home.get_children().live()]
        # Albums are grandchildren -- the only page model that does not sit directly under the
        # home page -- so they are collected from their own parent rather than assumed away.
        grandchildren = [p.specific for c in children for p in c.get_children().live()]
        # nothing may be missing: every page model, and every kind of content page, has a page in this list
        self.assertEqual({type(p) for p in [home, *children, *grandchildren]},
                         {m for m in get_page_models() if m is not Page})
        self.assertEqual({p.kind for p in children if isinstance(p, ContentPage)}, {k for k, _ in CONTENT_KINDS})
        paths = ["/"] + [f"/{p.slug}/" for p in children]
        # Built from slugs rather than from .url, which under i18n_patterns gives whichever
        # language happens to be active when it is read.
        paths += [f"/{p.get_parent().slug}/{p.slug}/" for p in grandchildren]
        paths += [f"/products/{c.slug}/" for c in ProductCategory.objects.live()]
        paths += [f"/brands/{b.slug}/" for b in Brand.objects.all()]
        paths += ["/styleguide/"]
        both = paths + ["/ar" + p for p in paths]
        return both + ["/sitemap.xml", "/robots.txt", "/health"]

    def test_anonymous_and_non_wagtail_users_get_404_everywhere(self):
        routes = self.routes()
        self.assertGreater(len(routes), 50)
        for user in (None, self.visitor):
            self.client.logout()
            if user:
                self.client.force_login(user)
            for host in ("opalgalaxy.ae", STAGING):
                for path in routes:
                    with self.subTest(user=user, host=host, path=path):
                        r = self.client.get(path + "?draft=1", HTTP_HOST=host)
                        self.assertEqual(r.status_code, 404)
                        self.assertNotIn("draft-banner", r.content.decode())
                for query in ("?utm_source=x&draft=1", "?draft=1&sent=1"):
                    self.assertEqual(self.client.get("/" + query, HTTP_HOST=host).status_code, 404)

    def test_the_same_urls_work_without_the_parameter_and_for_wagtail_users(self):
        for path in self.routes():
            if "styleguide" in path:                                      # exists on staging only
                continue
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path, HTTP_HOST="opalgalaxy.ae").status_code, 200)
                self.assertEqual(self.client.get(path + "?draft=0", HTTP_HOST="opalgalaxy.ae").status_code, 200)
        self.client.force_login(self.editor)
        for path in self.routes():
            if "styleguide" in path:
                continue
            with self.subTest(path=path, user="editor"):
                self.assertEqual(self.client.get(path + "?draft=1", HTTP_HOST="opalgalaxy.ae").status_code, 200)

    def test_the_admin_sign_in_page_is_not_affected(self):
        self.assertEqual(self.client.get("/admin/login/?draft=1").status_code, 200)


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
