"""Google tag (GA_MEASUREMENT_ID): on every public page when set, nowhere when unset."""
import os
import subprocess
import sys

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings

GA = "G-CXM0JSY3F4"
PAGES = ("/", "/ar/", "/products/vrf/", "/ar/brands/carrier/", "/maintenance/", "/duct-cleaning/", "/about/",
         "/ar/faq/", "/contact/", "/privacy/", "/styleguide/", "/no-such-page/")
LOADER = f'<script async src="https://www.googletagmanager.com/gtag/js?id={GA}"></script>'


class GoogleTagTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    @override_settings(GA_MEASUREMENT_ID=GA)
    def test_tag_is_in_the_head_of_every_public_page(self):
        for path in PAGES:
            with self.subTest(path=path):
                html = self.client.get(path).content.decode()
                head = html.split("</head>")[0]
                self.assertEqual(html.count(LOADER), 1)
                self.assertIn(LOADER, head)
                self.assertIn("window.dataLayer = window.dataLayer || [];", head)
                self.assertIn("function gtag(){dataLayer.push(arguments);}", head)
                self.assertIn("gtag('js', new Date());", head)
                self.assertEqual(html.count(f"gtag('config', '{GA}');"), 1)
                self.assertTrue(head.rstrip().endswith("</script>"))         # the last thing before </head>

    def test_no_tag_and_nothing_from_google_when_unset(self):
        self.assertEqual(settings.GA_MEASUREMENT_ID, "")
        for path in PAGES:
            html = self.client.get(path).content.decode()
            for text in ("googletagmanager", "gtag", "dataLayer", "google-analytics"):
                self.assertNotIn(text, html, path)

    @override_settings(GA_MEASUREMENT_ID=GA)
    def test_admin_previews_and_drafts_are_not_measured(self):
        from catalog.models import ProductCategory
        from core.models import HomePage
        for response in (HomePage.objects.get().make_preview_request(),
                         ProductCategory.objects.get(slug="vrf").make_preview_request(preview_mode="en")):
            self.assertNotIn("googletagmanager", response.content.decode())
        self.client.force_login(get_user_model().objects.create_superuser("root", password="x"))
        draft = self.client.get("/brands/carrier/?draft=1").content.decode()
        self.assertIn("draft-banner", draft)
        self.assertNotIn("googletagmanager", draft)
        self.assertNotIn("googletagmanager", self.client.get("/admin/").content.decode())
        self.assertIn(LOADER, self.client.get("/brands/carrier/").content.decode())   # the public page still is

    def test_setting_accepts_only_a_measurement_id(self):
        def read(value):
            clean = {k: v for k, v in os.environ.items() if k != "GA_MEASUREMENT_ID"}
            out = subprocess.run(
                [sys.executable, "-c", "import django;from django.conf import settings;django.setup();"
                                       "print(repr(settings.GA_MEASUREMENT_ID))"],
                env={**clean, "DJANGO_SETTINGS_MODULE": "opal.settings", "SECRET_KEY": "x",
                     **({} if value is None else {"GA_MEASUREMENT_ID": value})},
                cwd=settings.BASE_DIR, capture_output=True, text=True, check=True)
            return out.stdout.strip().splitlines()[-1]
        self.assertEqual(read(None), "''")
        self.assertEqual(read(GA), repr(GA))
        self.assertEqual(read(f"  {GA} "), repr(GA))
        for bad in ("", "UA-12345-1", "GTM-ABC123", "g-cxm0jsy3f4", "G-ABC');alert(1);//", "G-ABC\"><script>", "G-"):
            self.assertEqual(read(bad), "''", bad)

    def test_documented(self):
        self.assertIn("GA_MEASUREMENT_ID=\n", (settings.BASE_DIR / ".env.example").read_text())
        self.assertIn("GA_MEASUREMENT_ID", (settings.BASE_DIR / "README.md").read_text())
