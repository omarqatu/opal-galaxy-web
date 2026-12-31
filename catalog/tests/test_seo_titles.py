"""Optional SEO titles, brand pages without the shared category capacity, and the brand quote button."""
import re

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from catalog.models import Brand, ProductCategory, Supply
from core.models import ServicePage, SiteCopy

# path, the automatic English title, the automatic Arabic title: exactly as before the SEO fields.
PAGES = [
    ("/brands/o-general/", "O General air conditioning from Opal Galaxy, Dubai",
     "مكيفات O General من Opal Galaxy، دبي"),
    ("/products/cassette/", "{en} — Opal Galaxy, Dubai", "{ar} — Opal Galaxy، دبي"),
    ("/maintenance/", "{en} — Opal Galaxy, Dubai", "{ar} — Opal Galaxy، دبي"),
    ("/duct-cleaning/", "{en} — Opal Galaxy, Dubai", "{ar} — Opal Galaxy، دبي"),
]


def record(path):
    kind, slug = re.match(r"^/(?:(\w+)/)?([\w-]+)/$", path).groups()
    model = {"brands": Brand, "products": ProductCategory, None: ServicePage}[kind]
    return model.objects.get(slug=slug)


class SeoTitleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def html(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, path)
        return response.content.decode()

    def title(self, path):
        titles = re.findall(r"<title>(.*?)</title>", self.html(path), re.S)
        self.assertEqual(len(titles), 1)
        return titles[0]

    def automatic(self, path):
        obj, (en, ar) = record(path), next(p[1:] for p in PAGES if p[0] == path)
        names = (obj.title_en, obj.title_ar) if isinstance(obj, ServicePage) else \
            (getattr(obj, "name_en", ""), getattr(obj, "name_ar", ""))
        return en.format(en=names[0]), ar.format(ar=names[1])

    def test_every_seo_title_starts_empty(self):
        for model in (Brand, ProductCategory, ServicePage):
            self.assertEqual(set(model.objects.values_list("seo_title_en", "seo_title_ar")), {("", "")})

    def test_empty_keeps_the_automatic_title(self):
        for path, *_ in PAGES:
            with self.subTest(path=path):
                self.assertEqual((self.title(path), self.title("/ar" + path)), self.automatic(path))

    def test_set_title_is_the_complete_title_and_nothing_else_changes(self):
        for path, *_ in PAGES:
            with self.subTest(path=path):
                before = {p: self.html(p) for p in (path, "/ar" + path)}
                type(record(path)).objects.filter(pk=record(path).pk).update(
                    seo_title_en="Custom & complete", seo_title_ar="عنوان كامل مخصّص")
                for p, title in ((path, "Custom &amp; complete"), ("/ar" + path, "عنوان كامل مخصّص")):
                    self.assertEqual(self.title(p), title)
                    # H1, canonical, hreflang, links: the pages differ in <title> and nothing else.
                    # (The CSRF token of the quote form is new on every request.)
                    strip = lambda h: re.sub(r'<title>.*?</title>|name="csrfmiddlewaretoken" value="\w+"',  # noqa: E731
                                             "", h, flags=re.S)
                    self.assertEqual(strip(before[p]), strip(self.html(p)))

    def test_the_languages_are_independent(self):
        for path, *_ in PAGES:
            with self.subTest(path=path):
                en, ar = self.automatic(path)
                rows = type(record(path)).objects.filter(pk=record(path).pk)
                rows.update(seo_title_en="Only English")
                self.assertEqual((self.title(path), self.title("/ar" + path)), ("Only English", ar))
                rows.update(seo_title_en="", seo_title_ar="العربية فقط")
                self.assertEqual((self.title(path), self.title("/ar" + path)), (en, "العربية فقط"))

    def test_the_admin_forms_offer_both_fields(self):
        self.client.force_login(User.objects.create_superuser("seo-admin", password="x"))
        urls = [reverse("wagtailsnippets_catalog_brand:edit", args=[Brand.objects.first().pk]),
                reverse("wagtailsnippets_catalog_productcategory:edit", args=[ProductCategory.objects.first().pk]),
                reverse("wagtailadmin_pages:edit", args=[ServicePage.objects.get(slug="maintenance").pk])]
        for url in urls:
            page = self.client.get(url)
            self.assertContains(page, 'name="seo_title_en"')
            self.assertContains(page, 'name="seo_title_ar"')


class BrandPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def test_no_brand_page_shows_the_shared_capacity(self):
        # Every category gets a range the card would show, "ducted" included: in the seed it is
        # stated in tons, which card_range hides, so only six of O General's seven panels had it.
        self.assertEqual(ProductCategory.objects.get(slug="ducted").capacity_range, "1 – 28 ton")
        ProductCategory.objects.update(capacity_range="777 – 888 BTU")
        for brand in Brand.objects.all():
            for path in (f"/brands/{brand.slug}/", f"/ar/brands/{brand.slug}/"):
                with self.subTest(path=path):
                    html = self.client.get(path).content.decode()
                    self.assertNotIn("777", html)
                    self.assertEqual(html.count('<details class="tech"'), brand.supplies.count())
        self.assertEqual(Supply.objects.filter(brand__slug="o-general").count(), 7)

    def test_the_brands_own_specifications_stay(self):
        self.assertContains(self.client.get("/brands/o-general/"), 'class="tech__specs"')

    def test_category_pages_and_cards_keep_the_capacity(self):
        ProductCategory.objects.filter(slug="wall").update(capacity_range="777 – 888 BTU")
        for path in ("/products/wall/", "/ar/products/wall/"):
            hero = self.client.get(path).content.decode().split('class="page-hero__meta"')[1][:300]
            self.assertIn("777 – 888 BTU", hero)
        for path in ("/", "/products/vrf/"):
            self.assertContains(self.client.get(path), "777 – 888 BTU")

    def test_quote_button_wording(self):
        en = self.client.get("/brands/o-general/").content.decode()
        self.assertEqual(en.count(">Request a quote for O General</a>"), 2)
        self.assertNotIn("Request a O General quote", en)
        ar = self.client.get("/ar/brands/o-general/").content.decode()
        self.assertEqual(ar.count(">طلب عرض سعر لمنتجات O General</a>"), 2)


class SeoAndButtonMigrationTests(TransactionTestCase):
    """catalog 0005, core 0029 and core 0030 on existing rows, forwards and backwards."""
    OLD, NEW = "Request a {name} quote", "Request a quote for {name}"
    BEFORE = [("catalog", "0004_redesign_home"), ("core", "0028_photo_upload_receipt")]
    AFTER = [("catalog", "0005_seo_titles"), ("core", "0030_brand_quote_button")]

    def setUp(self):
        self.addCleanup(self.to_top)

    def to_top(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def migrate(self, targets):
        MigrationExecutor(connection).migrate(targets)
        return MigrationExecutor(connection).loader.project_state(targets).apps

    def round_trip(self, stored, *, edited_after=None):
        """(text after migrating, text after reversing)."""
        copies = self.migrate(self.BEFORE).get_model("core", "SiteCopy").objects
        copies.all().delete()
        copies.create(brand_cta_en=stored)
        copies = self.migrate(self.AFTER).get_model("core", "SiteCopy").objects
        after = copies.get().brand_cta_en
        self.assertEqual(copies.get().brand_cta_ar, "طلب عرض سعر لمنتجات {name}")
        if edited_after is not None:
            copies.update(brand_cta_en=edited_after)
        reversed_ = self.migrate(self.BEFORE).get_model("core", "SiteCopy").objects.get().brand_cta_en
        return after, reversed_

    def test_the_old_default_is_replaced_and_restored(self):
        self.assertEqual(self.round_trip(self.OLD), (self.NEW, self.OLD))

    def test_an_edited_text_is_never_touched(self):
        for text in ("Ask us about {name}", "request a {name} quote", self.OLD + " "):
            with self.subTest(text=text):
                self.assertEqual(self.round_trip(text), (text, text))

    def test_reversal_restores_only_the_exact_new_text(self):
        for text in ("Get a {name} price", self.NEW + "!", self.NEW.lower()):
            with self.subTest(text=text):
                self.assertEqual(self.round_trip(self.OLD, edited_after=text), (self.NEW, text))

    def test_seo_fields_are_added_empty_and_existing_rows_kept(self):
        apps = self.migrate(self.BEFORE)
        apps.get_model("catalog", "Brand").objects.create(slug="mig", name="Mig", about_en="Kept")
        apps.get_model("catalog", "ProductCategory").objects.create(slug="mig", name_en="Mig")
        apps = self.migrate(self.AFTER)
        brand = apps.get_model("catalog", "Brand").objects.get(slug="mig")
        self.assertEqual((brand.about_en, brand.seo_title_en, brand.seo_title_ar), ("Kept", "", ""))
        category = apps.get_model("catalog", "ProductCategory").objects.get(slug="mig")
        self.assertEqual((category.seo_title_en, category.seo_title_ar), ("", ""))
        # The previous release does not know the columns: its inserts still work after a rollback.
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO catalog_brand (slug, name, line_en, line_ar, about_en, about_ar, sort_order)"
                           " VALUES ('old-code', 'Old', '', '', '', '', 1) RETURNING seo_title_en")
            self.assertEqual(cursor.fetchone()[0], "")
        brand = self.migrate(self.BEFORE).get_model("catalog", "Brand").objects.get(slug="mig")
        self.assertEqual(brand.about_en, "Kept")


class SiteCopyDefaultTests(TestCase):
    def test_a_new_site_starts_with_the_new_wording(self):
        self.assertEqual(SiteCopy.load().brand_cta_en, "Request a quote for {name}")
