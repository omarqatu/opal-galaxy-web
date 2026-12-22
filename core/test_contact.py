"""Contact settings (Settings → إعدادات التواصل), WhatsApp and call buttons, the click log and the visitor's IP.

The weekly schedule, the summary, the review reminder, structured data and the migrations that moved
the fields here have their own files: test_contact_hours.py and test_contact_migrations.py."""
import datetime
import html as html_lib
import importlib
import re
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from catalog.models import Brand, ProductCategory
from core.clientip import client_ip
from core.models import ClickLog, ContactNumbers

BROWSER = "Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36"
SEEDED = "971541981593"


def page_paths():
    """One page of every type, in both languages."""
    category, brand = ProductCategory.objects.live().first(), Brand.objects.first()
    paths = ["/", f"/products/{category.slug}/", f"/brands/{brand.slug}/", "/maintenance/", "/duct-cleaning/",
             "/contact/", "/about/", "/faq/", "/privacy/", "/no-such-page/"]
    return paths + ["/ar" + p for p in paths]


def settings_post(**fields):
    """What the contact settings form expects: the fields, plus the weekly schedule's management
    form. Rows can be added by passing working_hours-N-… alongside a higher TOTAL_FORMS."""
    data = {"working_hours-TOTAL_FORMS": "0", "working_hours-INITIAL_FORMS": "0",
            "working_hours-MIN_NUM_FORMS": "0", "working_hours-MAX_NUM_FORMS": "7"}
    data.update({k: v for k, v in fields.items() if v is not None})
    return data


def admin_user(name, group=None, superuser=False):
    user = get_user_model().objects.create_user(name, password="x", is_superuser=superuser)
    if group:
        user.groups.add(Group.objects.get(name=group))
    return user


class ContactNumbersModelTests(TestCase):
    def test_numbers_are_rejected_unless_they_are_international_digits(self):
        for bad in ("0541981593", "+971541981593", "971 54 198 1593", "0971541981593",
                    "9715419815930123", "9715419"):
            with self.assertRaises(ValidationError) as caught:
                ContactNumbers(whatsapp_number=bad, call_number=SEEDED).full_clean(exclude=["site"])
            message = caught.exception.message_dict["whatsapp_number"][0]
            self.assertIn("971541981593", message)              # the error says what the format is
            self.assertIn("Digits only", message)

    def test_landlines_and_other_countries_are_accepted_alongside_uae_mobiles(self):
        for good in (SEEDED, "971501234567", "97143551234", "97125551234", "442071838750", "12125551234"):
            ContactNumbers(whatsapp_number=SEEDED, call_number=good).full_clean(exclude=["site"])

    def test_link_and_display_values_are_derived_from_the_stored_number(self):
        n = ContactNumbers(whatsapp_number=SEEDED, call_number=SEEDED)
        self.assertEqual((n.call_tel, n.call_display), ("+971541981593", "+971 54 198 1593"))
        self.assertTrue(n.whatsapp_on and n.same_number)
        n.whatsapp_enabled = False
        self.assertFalse(n.whatsapp_on or n.same_number)
        empty = ContactNumbers()
        self.assertEqual((empty.call_tel, empty.call_display, empty.whatsapp_on), ("", "", False))
        self.assertEqual(ContactNumbers(call_number="12345").call_tel, "")   # an invalid stored value makes no link

    def test_a_landline_is_grouped_as_a_landline_and_a_foreign_number_is_left_alone(self):
        self.assertEqual(ContactNumbers(call_number="97143551234").call_display, "+971 4 355 1234")
        self.assertEqual(ContactNumbers(call_number="442071838750").call_display, "+442071838750")
        self.assertEqual(ContactNumbers(call_number="97143551234").call_tel, "+97143551234")

    def test_the_number_is_stored_as_bare_digits_so_the_wa_me_address_stays_valid(self):
        n = ContactNumbers(whatsapp_number=SEEDED)
        self.assertEqual(n.whatsapp_number, "971541981593")      # no +, no spaces: site.js concatenates it
        self.assertEqual(n.wa_link, "https://wa.me/971541981593")
        self.assertEqual(ContactNumbers(whatsapp_number=SEEDED, whatsapp_enabled=False).wa_link, "")

    def test_email_address_and_maps_helpers_are_empty_until_they_are_filled(self):
        empty = ContactNumbers()
        self.assertEqual((empty.mailto_link, empty.maps_link, empty.address), ("", "", ""))
        n = ContactNumbers(email="info@example.com", address_en="St152", google_maps_url="https://maps.example/x")
        self.assertEqual(n.mailto_link, "mailto:info@example.com")
        self.assertEqual(n.maps_link, "https://maps.example/x")
        self.assertEqual(n.address, "St152")

    def test_labels_and_the_setting_name_are_bilingual(self):
        labels = {f.name: str(f.verbose_name) for f in ContactNumbers._meta.fields}
        self.assertEqual(str(ContactNumbers._meta.verbose_name), "إعدادات التواصل · Contact settings")
        self.assertEqual(labels["whatsapp_number"], "رقم الواتساب · WhatsApp")
        self.assertEqual(labels["call_number"], "رقم الاتصال · Telephone")
        self.assertEqual(labels["whatsapp_enabled"], "تفعيل زر الواتساب")
        self.assertEqual(labels["email"], "البريد الإلكتروني · Email")

    def test_the_model_keeps_its_name_so_the_admin_permission_still_applies(self):
        # Renaming the class would change the codename and silently drop the Admin group's access.
        self.assertEqual(ContactNumbers._meta.model_name, "contactnumbers")
        self.assertTrue(Permission.objects.filter(codename="change_contactnumbers").exists())

    def test_a_site_without_a_record_shows_no_buttons_and_no_error(self):
        self.assertEqual(self.client.get("/no-such-page/").status_code, 404)
        self.assertEqual(ContactNumbers.current().call_tel, "")

    def test_seed_fills_the_numbers_once_and_never_overwrites_them(self):
        call_command("seed_site", verbosity=0)
        n = ContactNumbers.current()
        self.assertEqual((n.whatsapp_number, n.call_number, n.whatsapp_enabled), (SEEDED, SEEDED, True))
        ContactNumbers.objects.update(whatsapp_number="971500000001", whatsapp_enabled=False)
        call_command("seed_site", force=True, verbosity=0)   # replaces the home page and so the site record
        n = ContactNumbers.current()
        self.assertEqual((n.whatsapp_number, n.call_number, n.whatsapp_enabled), ("971500000001", SEEDED, False))
        self.assertEqual(ContactNumbers.objects.count(), 1)


class ContactNumbersMigrationTests(TestCase):
    """core 0015: creates the Admin group and grants it the two permissions it still needs.

    Its other half — copying the numbers out of Company details — can no longer be replayed against
    the live models, because core 0019 dropped those columns. The real migration is exercised
    end to end, against populated data and in both directions, in test_contact_migrations.py."""

    def apply(self):
        from django.apps import apps
        importlib.import_module("core.migrations.0015_contact_numbers_data").apply(apps, None)

    def test_empty_database_gets_the_group_and_no_numbers(self):
        Group.objects.filter(name="Admin").delete()
        self.apply()
        self.assertFalse(ContactNumbers.objects.exists())
        codenames = set(Group.objects.get(name="Admin").permissions.values_list("codename", flat=True))
        self.assertEqual(codenames, {"access_admin", "change_contactnumbers", "view_clicklog"})

    def test_running_twice_keeps_numbers_entered_in_the_admin(self):
        call_command("seed_site", verbosity=0)
        ContactNumbers.objects.update(whatsapp_number="971500000001", call_number="971500000002", whatsapp_enabled=False)
        self.apply()
        self.apply()
        n = ContactNumbers.objects.get()
        self.assertEqual((n.whatsapp_number, n.call_number, n.whatsapp_enabled), ("971500000001", "971500000002", False))
        self.assertEqual(Group.objects.filter(name="Admin").count(), 1)

    def test_no_user_is_added_to_the_group_and_other_groups_gain_nothing(self):
        self.assertFalse(Group.objects.get(name="Admin").user_set.exists())
        for name in ("Editors", "Moderators"):
            codenames = Group.objects.get(name=name).permissions.values_list("codename", flat=True)
            self.assertNotIn("change_contactnumbers", codenames)
            self.assertNotIn("view_clicklog", codenames)


class ContactNumbersAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)
        cls.admin = admin_user("opal-admin", "Admin")
        cls.editor = admin_user("opal-editor", "Editors")
        cls.site_id = ContactNumbers.current().site_id
        cls.edit_url = reverse("wagtailsettings:edit", args=["core", "contactnumbers", cls.site_id])

    def test_admin_group_edits_the_numbers_and_the_site_follows_at_once(self):
        self.client.force_login(self.admin)
        page = self.client.get(self.edit_url)
        self.assertEqual(page.status_code, 200)
        for label in ("رقم الواتساب", "رقم الاتصال", "تفعيل زر الواتساب"):
            self.assertContains(page, label)
        self.assertIn("971541981593", self.client.get("/").content.decode())
        r = self.client.post(self.edit_url, settings_post(
            whatsapp_number="971500000001", call_number="971500000002", whatsapp_enabled="on"))
        self.assertEqual(r.status_code, 302)
        public = Client().get("/").content.decode()                  # no page cache: the next request has the new numbers
        self.assertIn('data-wa-number="971500000001"', public)
        self.assertIn('href="tel:+971500000002"', public)
        self.assertIn("+971 50 000 0002", public)
        self.assertNotIn("971541981593", public)

    def test_an_invalid_number_is_refused_with_a_clear_message(self):
        self.client.force_login(self.admin)
        r = self.client.post(self.edit_url, settings_post(
            whatsapp_number="0541981593", call_number="971541981593", whatsapp_enabled="on"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, html_lib.escape("اكتب الرقم بالصيغة الدولية بأرقام فقط"))
        self.assertEqual(ContactNumbers.current().whatsapp_number, SEEDED)

    def test_other_groups_cannot_open_or_change_the_settings(self):
        self.client.force_login(self.editor)
        self.assertEqual(self.client.get(reverse("wagtailadmin_home")).status_code, 200)   # they do reach the admin
        self.assertNotEqual(self.client.get(self.edit_url).status_code, 200)
        self.client.post(self.edit_url, settings_post(whatsapp_number="971500000001", call_number="971500000002"))
        self.assertEqual(ContactNumbers.current().whatsapp_number, SEEDED)

    def test_company_details_no_longer_offers_any_contact_field(self):
        self.client.force_login(admin_user("root", superuser=True))
        form = self.client.get(reverse("wagtailsettings:edit", args=["core", "companysettings"]), follow=True).content.decode()
        for name in ('name="phone"', 'name="phone_display"', 'name="whatsapp"', 'name="email"',
                     'name="address"', 'name="hours_short_en"', 'name="hours_full_en"'):
            self.assertNotIn(name, form)
        self.assertIn('name="legal_name"', form)                       # what it still owns
        self.assertIn('name="licence_en"', form)
        self.assertIn("إعدادات التواصل", form)                          # and where the rest went

    def test_both_tabs_are_offered_and_each_carries_its_own_fields(self):
        self.client.force_login(self.admin)
        form = self.client.get(self.edit_url).content.decode()
        self.assertIn("بيانات التواصل · Contact details", form)
        self.assertIn("أوقات العمل · Working hours", form)
        for name in ('name="call_number"', 'name="whatsapp_number"', 'name="email"', 'name="address_en"',
                     'name="address_ar"', 'name="google_maps_url"', 'name="hours_short_en"',
                     'name="hours_short_ar"', 'name="working_hours_note_en"', 'name="mark_summary_reviewed"'):
            self.assertIn(name, form)
        self.assertIn("working_hours-TOTAL_FORMS", form)                # the weekly schedule formset

    def test_numbers_email_and_links_are_laid_out_left_to_right_in_the_admin(self):
        self.client.force_login(self.admin)
        form = self.client.get(self.edit_url).content.decode()
        for name in ("call_number", "whatsapp_number", "email", "address_en", "google_maps_url"):
            field = [tag for tag in re.findall(r"<input [^>]*>", form) if f'name="{name}"' in tag]
            self.assertTrue(field, name)
            self.assertIn('dir="ltr"', field[0], name)

    def test_dashboard_panel_shows_both_numbers_and_links_to_the_settings(self):
        ContactNumbers.objects.update(call_number="971500000002")
        self.client.force_login(self.admin)
        home = self.client.get(reverse("wagtailadmin_home")).content.decode()
        panel = home.split('aria-labelledby="contact-settings-heading"')[1].split("</section>")[0]
        for text in ("إعدادات التواصل", "رقم الواتساب", "971541981593", "رقم الاتصال", "+971 50 000 0002"):
            self.assertIn(text, panel)
        self.assertIn(f'href="{self.edit_url}">تعديل · Edit</a>', panel)
        self.assertNotIn("button off", panel)
        ContactNumbers.objects.update(whatsapp_enabled=False)
        self.assertIn("button off", self.client.get(reverse("wagtailadmin_home")).content.decode())
        self.client.force_login(self.editor)                          # may see the numbers, gets no edit link
        home = self.client.get(reverse("wagtailadmin_home")).content.decode()
        panel = home.split('aria-labelledby="contact-settings-heading"')[1].split("</section>")[0]
        self.assertIn("+971 50 000 0002", panel)
        self.assertNotIn("<a ", panel)


class ContactButtonsTests(TestCase):
    """Every public WhatsApp and call link, on every page type, in both languages."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)
        ContactNumbers.objects.update(whatsapp_number="971500000001", call_number="971500000002")

    def get(self, path):
        return self.client.get(path).content.decode()

    def test_whatsapp_number_is_in_one_data_attribute_and_in_no_link_or_text(self):
        for path in page_paths():
            with self.subTest(path=path):
                html = self.get(path)
                self.assertNotIn("wa.me", html)
                self.assertEqual(html.count("971500000001"), 1)
                self.assertIn('<body data-wa-number="971500000001">', html)
                links = re.findall(r"<a [^>]*data-wa[ >][^>]*>", html)
                self.assertGreaterEqual(len(links), 3)                 # header, mobile bar, footer at least
                for link in links:
                    self.assertIn('href="#contact"', link)
                    self.assertRegex(link, r'data-wa-text="[^"]+"')
                self.assertNotIn("541981593", html)                    # nothing still reads the legacy columns

    def test_call_links_use_the_call_number_and_show_it_formatted(self):
        for path in page_paths():
            with self.subTest(path=path):
                html = self.get(path)
                links = re.findall(r'<a [^>]*href="tel:([^"]*)"([^>]*)>', html)
                self.assertGreaterEqual(len(links), 3)
                for number, rest in links:
                    self.assertEqual(number, "+971500000002")
                    self.assertIn("data-call", rest)
                # Structured data states the number in E.164; it is not page text, so it is set
                # aside before checking what a reader actually sees.
                body = re.sub(r"<script type=\"application/ld\+json\">.*?</script>", "", html, flags=re.S)
                self.assertIn('"telephone":"+971500000002"', html)
                for shown in re.findall(r"\+971[\d ]+", re.sub(r'href="tel:[^"]*"', "", body)):
                    self.assertEqual(shown.strip(), "+971 50 000 0002")

    def test_switching_whatsapp_off_removes_every_button_site_wide(self):
        ContactNumbers.objects.update(whatsapp_enabled=False)
        for path in page_paths():
            with self.subTest(path=path):
                html = self.get(path)
                for gone in ("data-wa", "971500000001", "wa.me", "btn-wa", "tool-btn--wa"):
                    self.assertNotIn(gone, html)
                self.assertIn('href="tel:+971500000002"', html)        # calls are unaffected
        self.assertIn('class="mbar mbar--fit"', self.get("/"))         # the mobile bar closes the gap

    def test_without_a_call_number_no_empty_call_link_is_left(self):
        ContactNumbers.objects.update(call_number="")
        for path in page_paths():
            with self.subTest(path=path):
                html = self.get(path)
                self.assertNotIn("tel:", html)
                self.assertNotIn("data-call", html)

    def test_phone_label_says_whatsapp_only_when_the_numbers_are_the_same(self):
        self.assertNotIn("Phone / WhatsApp", self.get("/"))
        self.assertNotIn("الهاتف / واتساب", self.get("/ar/"))
        ContactNumbers.objects.update(call_number="971500000001")
        self.assertIn("Phone / WhatsApp", self.get("/"))

    def messages(self, path):
        return {html_lib.unescape(m) for m in re.findall(r'data-wa-text="([^"]*)"', self.get(path))}

    def test_prefilled_message_names_the_product_or_brand_of_the_page(self):
        category, brand = ProductCategory.objects.live().first(), Brand.objects.first()
        self.assertEqual(self.messages("/"), {"Hello, I would like a quote"})
        self.assertEqual(self.messages("/ar/"), {"مرحباً، أريد عرض سعر"})
        # every button on the page, the header and footer ones included, carries the product or the brand
        self.assertEqual(self.messages(f"/products/{category.slug}/"), {f"Hello, I would like a quote for: {category.name_en}"})
        self.assertEqual(self.messages(f"/ar/products/{category.slug}/"), {f"مرحباً، أريد عرض سعر: {category.name_ar}"})
        self.assertEqual(self.messages(f"/brands/{brand.slug}/"), {f"Hello, I would like a quote for {brand.name}"})
        self.assertEqual(self.messages(f"/ar/brands/{brand.slug}/"), {f"مرحباً، أريد عرض سعر لمنتجات {brand.name}"})
        service = self.messages("/maintenance/")
        self.assertIn("Hello, I would like to ask about maintenance and spare parts.", service)   # the page's own button
        self.assertIn("Hello, I would like to ask about: Maintenance and spare parts", service)                # the header and footer

    def test_message_text_is_escaped_inside_the_attribute(self):
        brand = Brand.objects.first()
        Brand.objects.filter(pk=brand.pk).update(name='A"B<c>&d')
        html = self.get(f"/brands/{brand.slug}/")
        self.assertIn('data-wa-text="Hello, I would like a quote for A&quot;B&lt;c&gt;&amp;d"', html)

    def test_script_builds_the_address_on_click_and_logs_without_waiting(self):
        from django.conf import settings
        js = (settings.BASE_DIR / "static/js/site.js").read_text()
        handler = js.split("var onContact")[1].split("document.addEventListener(type, onContact")[0]
        self.assertIn("'https://wa.me/' + number", handler)
        self.assertIn("'\\n#' + refCode", handler)                    # the reference code ends the message
        self.assertNotIn("preventDefault", handler)                    # the browser follows the link itself, at once
        self.assertNotIn("await", js)
        log = js.split("var logClick")[1].split("var onContact")[0]
        self.assertIn("navigator.sendBeacon('/api/click-log/'", log)
        self.assertTrue(log.strip().startswith("= function (channel) {\n    try {"))   # a logging error can never stop the click
        self.assertIn("'ABCDEFGHJKLMNPQRSTUVWXYZ23456789', 4", js)    # no 0/O, no 1/I
        for key in ("landing_url", "referrer", "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "gclid"):
            self.assertIn(key, js)
        self.assertIn("sessionStorage", js)


@override_settings(SITE_BASE_URL="https://new.opal-galaxy.com")
class ClickLogEndpointTests(TestCase):
    URL = "/api/click-log/"

    def post(self, client=None, origin="http://testserver", agent=BROWSER, ip="198.51.100.7", cf_ip=None, **data):
        payload = {"channel": "whatsapp", "ref_code": "G7K2", "session_id": "abcdefgh12345678",
                   "page_url": "http://testserver/products/vrf/", **data}
        headers = {"HTTP_USER_AGENT": agent, "REMOTE_ADDR": ip}
        if cf_ip:
            headers["HTTP_CF_CONNECTING_IP"] = cf_ip
        if origin is not None:
            headers["HTTP_ORIGIN"] = origin
        return (client or self.client).post(self.URL, payload, **headers)

    def test_a_click_is_stored_with_its_attribution(self):
        r = self.post(landing_url="http://testserver/?utm_source=google&gclid=abc", referrer="https://www.google.com/",
                      utm_source="google", utm_medium="cpc", utm_campaign="vrf-dubai", utm_term="vrf", utm_content="ad1",
                      gclid="abc")
        self.assertEqual((r.status_code, r.content), (204, b""))
        row = ClickLog.objects.get()
        self.assertEqual((row.channel, row.ref_code, row.session_id, row.ip, row.user_agent),
                         ("whatsapp", "G7K2", "abcdefgh12345678", "198.51.100.7", BROWSER))
        self.assertEqual((row.page_url, row.landing_url, row.referrer),
                         ("http://testserver/products/vrf/", "http://testserver/?utm_source=google&gclid=abc", "https://www.google.com/"))
        self.assertEqual((row.utm_source, row.utm_medium, row.utm_campaign, row.utm_term, row.utm_content, row.gclid),
                         ("google", "cpc", "vrf-dubai", "vrf", "ad1", "abc"))
        self.assertLess(abs((timezone.now() - row.created_at).total_seconds()), 30)

    def test_call_clicks_and_the_configured_site_origin_are_accepted(self):
        self.post(channel="call", origin="https://new.opal-galaxy.com")
        self.assertEqual(ClickLog.objects.get().channel, "call")

    def test_the_view_runs_one_insert_and_nothing_else(self):
        with self.assertNumQueries(1) as queries:
            self.post()
        self.assertTrue(queries[0]["sql"].lstrip().upper().startswith("INSERT INTO"))
        with self.assertNumQueries(1):                                 # a repeat is still that one statement
            self.post()
        with self.assertNumQueries(0):                                 # a rejected request does not reach the database
            self.post(origin="https://evil.example")

    def test_only_post_is_allowed_and_no_csrf_token_is_needed(self):
        self.assertEqual(self.client.get(self.URL).status_code, 405)
        self.assertEqual(self.post(client=Client(enforce_csrf_checks=True)).status_code, 204)
        self.assertEqual(ClickLog.objects.count(), 1)

    def test_requests_from_another_origin_or_with_none_are_dropped_silently(self):
        for origin in ("https://evil.example", "https://testserver.evil.example", "null", "", None, "testserver"):
            r = self.post(origin=origin)
            self.assertEqual(r.status_code, 204)                       # nothing to learn from the answer
        self.assertFalse(ClickLog.objects.exists())

    def test_known_bots_and_empty_user_agents_are_dropped(self):
        bots = ("Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
                "Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)",
                "facebookexternalhit/1.1", "WhatsApp/2.23.20.0", "curl/8.5.0", "python-requests/2.32.0",
                "Mozilla/5.0 (X11; Linux x86_64) HeadlessChrome/120.0", "AhrefsBot/7.0; +http://ahrefs.com/robot/", "")
        for agent in bots:
            self.assertEqual(self.post(agent=agent).status_code, 204)
        self.assertFalse(ClickLog.objects.exists())
        phone = "Mozilla/5.0 (Linux; Android 11; CUBOT NOTE 20) AppleWebKit/537.36 Chrome/120.0 Mobile Safari/537.36"
        self.post(agent=phone)                                         # a real phone whose name contains "bot"
        self.assertEqual(ClickLog.objects.count(), 1)

    def test_malformed_identifiers_and_channels_are_dropped(self):
        for bad in ({"channel": "email"}, {"channel": ""}, {"ref_code": "G7K"}, {"ref_code": "G7K0"}, {"ref_code": "g7k2"},
                    {"ref_code": "G7K2AB"}, {"ref_code": "GOK2"}, {"ref_code": "G1K2"}, {"session_id": "short"},
                    {"session_id": "x" * 37}, {"session_id": "abc def 12345"}, {"session_id": "<script>12345"}):
            self.assertEqual(self.post(**bad).status_code, 204)
        self.assertFalse(ClickLog.objects.exists())
        self.post(ref_code="G7K2A")                                    # five characters are fine
        self.assertEqual(ClickLog.objects.count(), 1)

    def test_text_fields_are_cleaned_and_cut_to_length(self):
        self.post(page_url="http://testserver/" + "a" * 600, utm_source="goo\ngle\x00\t ", utm_campaign="c" * 400,
                  gclid="g" * 500, referrer="  https://ref.example/  ", agent=BROWSER + "z" * 400)
        row = ClickLog.objects.get()
        self.assertEqual(len(row.page_url), 500)
        self.assertEqual(row.utm_source, "goo gle")
        self.assertEqual((len(row.utm_campaign), len(row.gclid), len(row.user_agent)), (150, 200, 300))
        self.assertEqual(row.referrer, "https://ref.example/")

    def test_same_session_code_and_channel_within_ten_minutes_is_logged_once(self):
        for _ in range(3):
            self.assertEqual(self.post().status_code, 204)
        self.assertEqual(ClickLog.objects.count(), 1)
        self.post(channel="call")                                      # the call button on the same page view is its own click
        self.post(ref_code="H8M3")                                     # another page view
        self.post(session_id="zzzzzzzz12345678")                       # another visitor
        self.assertEqual(ClickLog.objects.count(), 4)

    def test_the_same_click_counts_again_after_ten_minutes(self):
        self.post()
        ClickLog.objects.update(created_at=timezone.now() - datetime.timedelta(minutes=9, seconds=30))
        self.post()
        self.assertEqual(ClickLog.objects.count(), 1)
        ClickLog.objects.update(created_at=timezone.now() - datetime.timedelta(minutes=10, seconds=5))
        self.post()
        self.assertEqual(ClickLog.objects.count(), 2)

    @override_settings(CLICK_LOG_MAX_PER_IP_HOUR=3)
    def test_clicks_over_the_hourly_ip_cap_are_dropped_silently(self):
        codes = ["A2B3", "C4D5", "E6F7", "G8H9", "J2K3"]
        for code in codes:
            self.assertEqual(self.post(ref_code=code).status_code, 204)    # the answer never changes
        self.assertEqual(list(ClickLog.objects.order_by("pk").values_list("ref_code", flat=True)), codes[:3])
        self.post(ref_code="L4M5", ip="198.51.100.8")                      # the cap is per IP
        self.assertEqual(ClickLog.objects.count(), 4)
        ClickLog.objects.filter(ip="198.51.100.7").update(created_at=timezone.now() - datetime.timedelta(minutes=61))
        self.post(ref_code="N6P7")                                         # an hour later the IP may log again
        self.assertEqual(ClickLog.objects.filter(ref_code="N6P7").count(), 1)

    def test_default_cap_is_thirty_and_configurable(self):
        from django.conf import settings
        self.assertEqual(settings.CLICK_LOG_MAX_PER_IP_HOUR, 30)

    def test_a_click_never_calls_the_webhook(self):
        with override_settings(N8N_LEAD_WEBHOOK_URL="https://n8n.example/hook", N8N_WEBHOOK_SECRET="s"), mock.patch("requests.post") as post, \
                mock.patch("requests.request") as request:
            self.post()
            self.post(channel="call")
        self.assertEqual(ClickLog.objects.count(), 2)
        post.assert_not_called()
        request.assert_not_called()

    def test_a_database_error_still_answers_204(self):
        with mock.patch("core.views.connection") as connection:
            connection.cursor.side_effect = RuntimeError("database away")
            with self.assertLogs("core.views", level="ERROR"):
                self.assertEqual(self.post().status_code, 204)

    def test_ip_comes_from_cloudflare_only_when_cloudflare_connected(self):
        self.post(ref_code="A2B3", ip="198.51.100.7", cf_ip="203.0.113.9")   # header sent straight to the origin
        self.post(ref_code="C4D5", ip="173.245.48.10", cf_ip="203.0.113.9")
        ips = dict(ClickLog.objects.values_list("ref_code", "ip"))
        self.assertEqual(ips, {"A2B3": "198.51.100.7", "C4D5": "203.0.113.9"})


class ClientIpTests(SimpleTestCase):
    def ip(self, remote, **headers):
        return client_ip(RequestFactory().get("/", REMOTE_ADDR=remote, **headers))

    def test_direct_connection_uses_remote_addr_and_ignores_every_header(self):
        self.assertEqual(self.ip("198.51.100.7"), "198.51.100.7")
        self.assertEqual(self.ip("198.51.100.7", HTTP_CF_CONNECTING_IP="203.0.113.9", HTTP_X_FORWARDED_FOR="203.0.113.9"),
                         "198.51.100.7")

    def test_cloudflare_header_is_used_only_for_connections_from_cloudflare(self):
        self.assertEqual(self.ip("173.245.48.10", HTTP_CF_CONNECTING_IP="203.0.113.9"), "203.0.113.9")
        self.assertEqual(self.ip("2606:4700::1", HTTP_CF_CONNECTING_IP="2001:db8::5"), "2001:db8::5")
        self.assertEqual(self.ip("173.245.48.10"), "173.245.48.10")                               # no header
        self.assertEqual(self.ip("173.245.48.10", HTTP_CF_CONNECTING_IP="not-an-ip"), "173.245.48.10")
        self.assertEqual(self.ip("173.245.48.10", HTTP_X_FORWARDED_FOR="203.0.113.9"), "173.245.48.10")  # XFF alone is never the visitor

    def test_behind_our_own_proxy_the_last_hop_it_recorded_is_the_peer(self):
        # visitor -> Cloudflare -> our proxy (private address): the proxy appended Cloudflare's address
        self.assertEqual(self.ip("10.0.1.5", HTTP_X_FORWARDED_FOR="203.0.113.9, 173.245.48.10",
                                 HTTP_CF_CONNECTING_IP="203.0.113.9"), "203.0.113.9")
        # somebody reaches the proxy directly and forges both headers: the proxy's own entry wins
        self.assertEqual(self.ip("10.0.1.5", HTTP_X_FORWARDED_FOR="173.245.48.10, 198.51.100.7",
                                 HTTP_CF_CONNECTING_IP="203.0.113.9"), "198.51.100.7")
        self.assertEqual(self.ip("172.18.0.3", HTTP_X_FORWARDED_FOR="garbage"), "172.18.0.3")
        self.assertEqual(self.ip("127.0.0.1"), "127.0.0.1")

    def test_ipv4_mapped_addresses_and_unusable_values(self):
        self.assertEqual(self.ip("::ffff:173.245.48.10", HTTP_CF_CONNECTING_IP="203.0.113.9"), "203.0.113.9")
        self.assertIsNone(self.ip(""))

    @override_settings(TRUSTED_PROXY_NETS=())
    def test_with_no_trusted_proxy_only_remote_addr_counts(self):
        self.assertEqual(self.ip("10.0.1.5", HTTP_X_FORWARDED_FOR="173.245.48.10", HTTP_CF_CONNECTING_IP="203.0.113.9"),
                         "10.0.1.5")


class ClickLogAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = admin_user("opal-admin", "Admin")
        cls.editor = admin_user("opal-editor", "Editors")
        cls.root = admin_user("root", superuser=True)
        now = timezone.now()
        rows = [("whatsapp", "A2B3", "google", "cpc", "vrf-dubai", 0), ("call", "C4D5", "google", "cpc", "chillers", 1),
                ("whatsapp", "E6F7", "facebook", "paid", "summer", 3), ("call", "G8H9", "", "", "", 40)]
        for channel, ref, source, medium, campaign, days in rows:
            ClickLog.objects.create(channel=channel, ref_code=ref, session_id="abcdefgh12345678", utm_source=source,
                                    utm_medium=medium, utm_campaign=campaign, page_url=f"https://x.example/{ref}",
                                    ip="198.51.100.7", user_agent=BROWSER, created_at=now - datetime.timedelta(days=days))

    def refs(self, query=""):
        html = self.client.get(reverse("click_log:index") + query).content.decode()
        return {ref for ref in ("A2B3", "C4D5", "E6F7", "G8H9") if ref in html}

    def test_admin_group_sees_the_listing_in_the_menu_and_others_do_not(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.refs(), {"A2B3", "C4D5", "E6F7", "G8H9"})
        self.assertContains(self.client.get(reverse("wagtailadmin_home")), reverse("click_log:index"))
        self.client.force_login(self.editor)
        self.assertNotEqual(self.client.get(reverse("click_log:index")).status_code, 200)
        self.assertNotContains(self.client.get(reverse("wagtailadmin_home")), reverse("click_log:index"))

    def test_filters_by_channel_source_campaign_and_date(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.refs("?channel=call"), {"C4D5", "G8H9"})
        self.assertEqual(self.refs("?utm_source=goog"), {"A2B3", "C4D5"})
        self.assertEqual(self.refs("?utm_medium=paid"), {"E6F7"})
        self.assertEqual(self.refs("?utm_campaign=vrf"), {"A2B3"})
        day = timezone.localdate()
        since = (day - datetime.timedelta(days=2)).isoformat()
        self.assertEqual(self.refs(f"?created_at_from={since}&created_at_to={day.isoformat()}"), {"A2B3", "C4D5"})
        self.assertEqual(self.refs(f"?created_at_to={(day - datetime.timedelta(days=30)).isoformat()}"), {"G8H9"})
        self.assertEqual(self.refs(f"?channel=whatsapp&created_at_from={since}"), {"A2B3"})

    def test_csv_export_follows_the_filters(self):
        import csv
        import io
        self.client.force_login(self.admin)
        r = self.client.get(reverse("click_log:index") + "?export=csv&channel=whatsapp")
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/csv", r["Content-Type"])
        self.assertIn("opal-click-log", r["Content-Disposition"])
        body = b"".join(r.streaming_content).decode() if r.streaming else r.content.decode()
        rows = list(csv.reader(io.StringIO(body)))
        self.assertEqual(len(rows), 3)                                 # the heading and the two WhatsApp clicks
        self.assertEqual(len(rows[0]), 15)
        flat = " ".join(" ".join(row) for row in rows[1:])
        for text in ("A2B3", "E6F7", "vrf-dubai", "198.51.100.7", "https://x.example/A2B3"):
            self.assertIn(text, flat)
        self.assertNotIn("C4D5", flat)

    def test_one_click_can_be_inspected(self):
        self.client.force_login(self.admin)
        row = ClickLog.objects.get(ref_code="A2B3")
        page = self.client.get(reverse("click_log:inspect", args=[row.pk]))
        self.assertContains(page, "vrf-dubai")
        self.assertContains(page, "198.51.100.7")

    def test_nobody_can_add_edit_or_delete_a_click_in_the_admin(self):
        row = ClickLog.objects.first()
        for user in (self.admin, self.root):
            self.client.force_login(user)
            for name, args in (("add", []), ("edit", [row.pk]), ("delete", [row.pk])):
                url = reverse(f"click_log:{name}", args=args)
                self.assertNotEqual(self.client.get(url).status_code, 200, (user.username, name))
                self.client.post(url, {"channel": "call", "ref_code": "ZZZZ"})
            listing = self.client.get(reverse("click_log:index")).content.decode()
            self.assertNotIn(reverse("click_log:add"), listing)
            self.assertNotIn(reverse("click_log:edit", args=[row.pk]), listing)
        self.assertEqual(ClickLog.objects.count(), 4)
        self.assertFalse(ClickLog.objects.filter(ref_code="ZZZZ").exists())
