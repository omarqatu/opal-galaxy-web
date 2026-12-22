"""The quote form: Lead, validation, spam rules, Turnstile, the n8n notification and the resend command."""
import csv
import datetime
import hashlib
import hmac
import io
import json
import os
import re
import subprocess
import sys
import threading
import uuid
from html.parser import HTMLParser
from io import StringIO
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from catalog.models import Brand, ProductCategory
from core import leads
from core.forms import EMIRATES, MESSAGES, LeadForm, hidden_fields, normalize_mobile
from core.models import ClickLog, ContactNumbers, DuplicateAttempt, Lead

BROWSER = "Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36"
WEBHOOK = {"N8N_LEAD_WEBHOOK_URL": "https://n8n.example/webhook/opal-lead", "N8N_WEBHOOK_SECRET": "shared-secret"}
TURNSTILE_ON = {"TURNSTILE_BYPASS": False, "TURNSTILE_SITE_KEY": "1x00000000000000000000AA",
                "TURNSTILE_SECRET_KEY": "1x0000000000000000000000000000000AA"}


class FormReader(HTMLParser):
    """Reads <form id="quote"> the way a browser would send it untouched: hidden and text inputs with
    their values, the checked radio of each group, the selected (or first) option of each select."""

    def __init__(self):
        super().__init__()
        self.inside, self.data, self.attrs, self.select, self.options, self.textarea = False, {}, [], None, [], None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form" and a.get("id") == "quote":
            self.inside = True
        if not self.inside:
            return
        if tag in ("input", "select", "textarea", "abbr"):
            self.attrs.append((tag, a))
        if tag == "input":
            kind = a.get("type", "text")
            if kind == "radio":
                if "checked" in a:
                    self.data[a["name"]] = a.get("value", "")
            else:
                self.data[a["name"]] = a.get("value", "")
        elif tag == "select":
            self.select, self.options = a["name"], []
        elif tag == "option" and self.select:
            self.options.append((a.get("value", ""), "selected" in a))
        elif tag == "textarea":
            self.textarea, self.data[a["name"]] = a["name"], ""

    def handle_data(self, data):
        if self.inside and self.textarea:
            self.data[self.textarea] += data

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False
        elif tag == "select" and self.select:
            chosen = [v for v, selected in self.options if selected]
            self.data[self.select] = chosen[0] if chosen else (self.options[0][0] if self.options else "")
            self.select = None
        elif tag == "textarea":
            self.textarea = None


def read_form(html):
    reader = FormReader()
    reader.feed(html)
    return reader


def staff(name, group=None, superuser=False):
    user = get_user_model().objects.create_user(name, password="x", is_superuser=superuser)
    if group:
        user.groups.add(Group.objects.get(name=group))
    return user


def lead(**kwargs):
    return Lead.objects.create(**{"phone": "971501234567", **kwargs})


# ---------------------------------------------------------------- phone and form rules
class PhoneNormalizationTests(SimpleTestCase):
    def test_uae_mobiles_in_every_usual_spelling_become_9715xxxxxxxx(self):
        for typed in ("0501234567", "050 123 4567", "050-123-4567", "(050) 123.4567", "501234567", "+971501234567",
                      "+971 50 123 4567", "971501234567", "00971501234567", "+971 (0)50 123 4567", "9710501234567",
                      "٠٥٠١٢٣٤٥٦٧", "+٩٧١ ٥٠ ١٢٣ ٤٥٦٧", "۰۵۰۱۲۳۴۵۶۷", "‎+971 50 123 4567‏", "  0501234567  "):
            self.assertEqual(normalize_mobile(typed), "971501234567", typed)
        self.assertEqual(normalize_mobile("0589990001"), "971589990001")

    def test_everything_else_is_refused(self):
        # +966501234567 was here while only UAE mobiles were taken; it is a valid Saudi mobile and is
        # now accepted, under test_a_number_from_any_country_is_accepted_when_it_carries_its_country_code.
        for typed in ("", "12", "050123456", "05012345678", "0401234567", "+97145551234",
                      "+15551234567", "971601234567", "abc", "050123456a", "0501234567 ext 5", "05٠١٢٣", None,
                      "0501234567;drop", "+971+501234567"):
            self.assertEqual(normalize_mobile(typed), "", typed)

    def test_a_number_from_any_country_is_accepted_when_it_carries_its_country_code(self):
        for typed, expected in (("+966 50 123 4567", "966501234567"),      # Saudi Arabia
                                ("00966501234567", "966501234567"),        # the 00 prefix
                                ("966501234567", "966501234567"),          # no plus sign
                                ("+20 100 123 4567", "201001234567"),      # Egypt
                                ("+44 7400 123456", "447400123456"),       # United Kingdom
                                ("+91 98765 43210", "919876543210"),       # India
                                ("+1 415 555 2671", "14155552671"),        # a plan with no mobile prefix
                                ("+٩٦٦ ٥٠ ١٢٣ ٤٥٦٧", "966501234567")):     # Arabic-Indic digits
            self.assertEqual(normalize_mobile(typed), expected, typed)

    def test_a_number_without_a_country_code_is_still_read_as_a_uae_one(self):
        """Whoever types 050 123 4567 in Dubai must go on being understood exactly as before."""
        self.assertEqual(normalize_mobile("0501234567"), "971501234567")
        self.assertEqual(normalize_mobile("501234567"), "971501234567")

    def test_a_foreign_landline_or_an_invented_number_is_still_refused(self):
        for typed in ("+966 11 123 4567",      # Riyadh landline
                      "+44 20 7946 0958",      # London landline
                      "+20 2 2735 0000",       # Cairo landline
                      "+966 50 000",           # too short for its plan
                      "+966 50 1234 56789",    # too long for its plan
                      "+999 50 123 4567",      # no such country code
                      "+0 50 123 4567"):
            self.assertEqual(normalize_mobile(typed), "", typed)

    def test_the_stored_shape_did_not_change(self):
        """Digits only, no plus sign, country code first — the same shape the UAE numbers had."""
        for typed in ("+966 50 123 4567", "0501234567", "+44 7400 123456"):
            stored = normalize_mobile(typed)
            self.assertTrue(stored.isdigit(), stored)
            self.assertFalse(stored.startswith(("+", "00", "0")), stored)


class LeadFormTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def test_phone_is_the_only_required_field(self):
        self.assertEqual([name for name, field in LeadForm().fields.items() if field.required], ["phone"])
        form = LeadForm({"phone": "050 123 4567"})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.lead_fields(), {
            "phone": "971501234567", "name": "", "customer_type": "", "product": "", "brand": "", "quantity": None,
            "emirate": "", "installation": None, "notes": ""})
        missing = LeadForm({"name": "No phone"}, lang="ar")
        self.assertFalse(missing.is_valid())
        self.assertEqual(missing.errors["phone"], [MESSAGES["phone"]["ar"]])

    def test_model_allows_every_field_but_the_phone_to_be_empty(self):
        required = [f.name for f in Lead._meta.fields
                    if not (f.blank or f.null or f.has_default() or f.primary_key)]
        self.assertEqual(required, ["phone"])
        only_phone = Lead(phone="971501234567")
        only_phone.full_clean()
        only_phone.save()
        self.assertEqual((only_phone.notification_status, only_phone.notified_at, only_phone.installation),
                         ("pending", None, None))

    def test_every_text_field_has_a_maximum_length(self):
        for name, field in LeadForm().fields.items():
            self.assertTrue(field.max_length, name)
        too_long = {"phone": "0501234567", "name": "n" * 121, "notes": "x" * 4001, "qty": "1" * 13}
        form = LeadForm(too_long, lang="en")
        self.assertFalse(form.is_valid())
        self.assertEqual(sorted(form.errors), ["name", "notes", "qty"])
        self.assertEqual(form.errors["notes"], [MESSAGES["long"]["en"]])
        self.assertTrue(LeadForm({"phone": "0501234567", "name": "n" * 120, "notes": "x" * 4000}).is_valid())

    def test_notes_and_name_with_links_are_refused(self):
        for text in ("see http://spam.example", "HTTPS://Spam.example/x", "www.spam.example", "visit spam-site.com now",
                     "cheap-ac.ae", "ftp://files.example", "best prices at shop.online"):
            form = LeadForm({"phone": "0501234567", "notes": text}, lang="en")
            self.assertFalse(form.is_valid(), text)
            self.assertEqual(form.errors["notes"], [MESSAGES["link"]["en"]])
        self.assertFalse(LeadForm({"phone": "0501234567", "name": "www.spam.example"}).is_valid())
        for text in ("Villa in Al Barsha, 4 units of 2.5 TR each. Call after 5 pm.", "Model 42QHC018 / 38QHC018, R410A",
                     "نحتاج ٤ وحدات سبليت 2.5 طن. التوريد خلال أسبوع.", "Delivery Sat.Sun ok, approx. 3.5 m ducts"):
            self.assertTrue(LeadForm({"phone": "0501234567", "notes": text}).is_valid(), text)

    def test_quantity_accepts_arabic_digits_and_refuses_nonsense(self):
        for typed, expected in (("12", 12), ("١٢", 12), ("1,200", 1200), (" 7 ", 7), ("", None)):
            form = LeadForm({"phone": "0501234567", "qty": typed})
            self.assertTrue(form.is_valid(), typed)
            self.assertEqual(form.cleaned_data["qty"], expected)
        for typed in ("0", "-3", "1.5", "many", "100001"):
            form = LeadForm({"phone": "0501234567", "qty": typed}, lang="ar")
            self.assertEqual(form.errors.get("qty"), [MESSAGES["quantity"]["ar"]], typed)

    def test_choices_that_the_form_does_not_offer_are_dropped(self):
        form = LeadForm({"phone": "0501234567", "type": "hacker", "emirate": "Mars", "install": "maybe",
                         "unit": "no-such-product", "brand": "<script>"})
        self.assertTrue(form.is_valid())
        self.assertEqual({k: v for k, v in form.lead_fields().items() if k != "phone"},
                         {"name": "", "customer_type": "", "product": "", "brand": "", "quantity": None,
                          "emirate": "", "installation": None, "notes": ""})
        category, brand = ProductCategory.objects.live().first(), Brand.objects.first()
        form = LeadForm({"phone": "0501234567", "type": "company", "emirate": "Abu Dhabi", "install": "yes",
                         "unit": category.slug, "brand": brand.slug})
        self.assertTrue(form.is_valid())
        fields = form.lead_fields()
        self.assertEqual((fields["customer_type"], fields["emirate"], fields["installation"], fields["product"], fields["brand"]),
                         ("company", "Abu Dhabi", True, category.slug, brand.slug))
        for unit, brand_value in (("duct-cleaning", "other"), ("maintenance", "")):
            form = LeadForm({"phone": "0501234567", "unit": unit, "brand": brand_value})
            self.assertTrue(form.is_valid())
            self.assertEqual((form.cleaned_data["unit"], form.cleaned_data["brand"]), (unit, brand_value))

    def test_hidden_fields_are_cleaned_and_cut_and_never_carry_the_page(self):
        cleaned = hidden_fields({
            "landing_url": "https://x.example/?" + "a" * 600, "referrer": " https://ref.example/\n<b> ",
            "utm_source": "goo\x00gle", "utm_campaign": "c" * 400, "gclid": "g" * 500, "ref_code": "G7K2",
            "session_id": "abcdefgh12345678", "page_url": "https://evil.example/", "page_product": "forged",
            "page_brand": "forged"})
        self.assertEqual(len(cleaned["landing_url"]), 500)
        self.assertEqual(cleaned["referrer"], "https://ref.example/ <b>")
        self.assertEqual(cleaned["utm_source"], "goo gle")
        self.assertEqual((len(cleaned["utm_campaign"]), len(cleaned["gclid"])), (150, 200))
        self.assertEqual((cleaned["ref_code"], cleaned["session_id"]), ("G7K2", "abcdefgh12345678"))
        for forged in ("page_url", "page_product", "page_brand"):
            self.assertNotIn(forged, cleaned)
        bad = hidden_fields({"ref_code": "<img>", "session_id": "x y"})
        self.assertEqual((bad["ref_code"], bad["session_id"], bad["utm_source"]), ("", "", ""))


# ---------------------------------------------------------------- the form on every page
class FormOnEveryPageTests(TestCase):
    """One shared form (templates/includes/contact.html) on every page type, in both languages."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)
        cls.category = ProductCategory.objects.live().get(slug="vrf")
        cls.brand = Brand.objects.get(slug="carrier")
        # path -> (page_product, page_brand, product preselected, brand preselected)
        cls.pages = {
            "/": ("", "", "", ""),
            "/products/vrf/": ("vrf", "", "vrf", ""),
            "/brands/carrier/": ("", "carrier", "", "carrier"),
            "/maintenance/": ("maintenance", "", "maintenance", ""),
            "/duct-cleaning/": ("duct-cleaning", "", "duct-cleaning", ""),
            "/contact/": ("", "", "", ""),
            "/about/": ("", "", "", ""),
            "/faq/": ("", "", "", ""),
            "/privacy/": ("", "", "", ""),
        }

    def both_languages(self):
        for path, expected in self.pages.items():
            yield path, "en", expected
            yield "/ar" + path, "ar", expected

    def test_there_is_one_form_template_and_one_form_per_page(self):
        """Exactly one form template on the public site, and exactly one form on every page.

        Admin templates are excluded: they are behind the Wagtail login and are never part of a
        page a visitor sees, so a form in one says nothing about the public site. They are
        recognised by following {% extends %} up to the Wagtail admin base, rather than by
        directory, so a new admin template cannot slip past this by living somewhere unexpected --
        and an admin template that extends another of ours is still recognised.
        """
        import pathlib
        import re
        templates = pathlib.Path(settings.BASE_DIR / "templates")
        extends = re.compile(r"{%\s*extends\s+[\"\']([^\"\']+)[\"\']")

        def is_admin_template(path, seen=None):
            seen = seen or set()
            if path in seen or not path.exists():
                return False
            seen.add(path)
            text = path.read_text()
            if "core/admin" in str(path):
                return True
            match = extends.search(text)
            if not match:
                return False
            parent = match.group(1)
            if parent.startswith("wagtailadmin/"):
                return True
            return is_admin_template(templates / parent, seen)

        with_form = [str(p.relative_to(templates)) for p in templates.rglob("*.html")
                     if "<form" in p.read_text() and not is_admin_template(p)]
        self.assertEqual(with_form, ["includes/contact.html"])
        for path, _lang, _expected in self.both_languages():
            html = self.client.get(path).content.decode()
            self.assertEqual(html.count('<form id="quote"'), 1, path)
            self.assertEqual(html.count("<form"), 1, path)
        self.assertNotIn("<form", self.client.get("/no-such-page/").content.decode())

    def test_only_the_phone_is_marked_required(self):
        for path, _lang, _expected in self.both_languages():
            with self.subTest(path=path):
                form = read_form(self.client.get(path).content.decode())
                required = [a.get("name") for tag, a in form.attrs if "required" in a or a.get("aria-required") == "true"]
                self.assertEqual(required, ["phone"])
                self.assertEqual(sum(1 for tag, _ in form.attrs if tag == "abbr"), 1)        # one asterisk, on the phone
                for tag, a in form.attrs:                                                   # nothing else the browser could refuse
                    for rule in ("pattern", "min", "max", "minlength", "step"):
                        self.assertNotIn(rule, a, (path, a.get("name")))
                    self.assertNotIn(a.get("type"), ("number", "email", "url"), (path, a.get("name")))

    def test_visible_fields_are_the_same_nine_as_before(self):
        form = read_form(self.client.get("/").content.decode())
        visible = [a["name"] for tag, a in form.attrs if tag != "abbr" and a.get("type") != "hidden" and a["name"] != "website"]
        self.assertEqual(sorted(set(visible)), sorted(["name", "phone", "type", "unit", "brand", "qty", "emirate", "install", "notes"]))
        hidden = [a["name"] for tag, a in form.attrs if a.get("type") == "hidden"]
        for name in ("csrfmiddlewaretoken", "lang", "source_page", "landing_url", "referrer", "utm_source", "utm_medium",
                     "utm_campaign", "utm_term", "utm_content", "gclid", "ref_code", "session_id"):
            self.assertIn(name, hidden)
        self.assertEqual((form.data["type"], form.data["emirate"], form.data["install"]), ("contractor", "Dubai", "no"))

    def test_the_emirate_list_is_the_seven_emirates_and_outside_the_uae(self):
        html = self.client.get("/").content.decode()
        select = html.split('<select name="emirate">')[1].split("</select>")[0]
        self.assertEqual(re.findall(r'value="([^"]*)"', select), list(EMIRATES))
        self.assertEqual(list(EMIRATES), ["Dubai", "Sharjah", "Ajman", "Abu Dhabi", "Umm Al Quwain",
                                          "Ras Al Khaimah", "Fujairah", "Outside the UAE"])
        self.assertNotIn('value="Other"', select)      # it meant "an emirate not listed"; all seven are listed now

    def test_every_emirate_is_shown_in_arabic_on_the_arabic_form(self):
        select = (self.client.get("/ar/").content.decode()
                  .split('<select name="emirate">')[1].split("</select>")[0])
        for label in ("دبي", "الشارقة", "عجمان", "أبوظبي", "أم القيوين", "رأس الخيمة", "الفجيرة",
                      "خارج الإمارات"):
            self.assertIn(">" + label + "<", select)

    def test_an_emirate_the_form_does_not_offer_is_dropped(self):
        """Including "Other", which the form no longer offers: it is not stored on a new request."""
        for typed in ("Other", "Mars", "dubai", ""):
            form = LeadForm({"phone": "0501234567", "emirate": typed})
            self.assertTrue(form.is_valid(), form.errors)
            self.assertEqual(form.lead_fields()["emirate"], "", typed)
        form = LeadForm({"phone": "0501234567", "emirate": "Ras Al Khaimah"})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.lead_fields()["emirate"], "Ras Al Khaimah")

    def test_a_request_already_stored_as_other_keeps_that_answer(self):
        """"Other" meant "an emirate not in the list", never "outside the UAE": it is left as it was."""
        saved = lead(emirate="Other")
        saved.refresh_from_db()
        self.assertEqual(saved.emirate, "Other")

    def test_script_adds_no_validation_of_its_own(self):
        js = (settings.BASE_DIR / "static/js/site.js").read_text()
        for word in ("checkValidity", "setCustomValidity", "reportValidity", "noValidate", ".required"):
            self.assertNotIn(word, js)
        part = js.split("var quoteForm")[1].split("// WhatsApp and call buttons")[0]
        self.assertNotIn("preventDefault", part)                       # sending is never stopped by the script
        self.assertIn("input[data-track]", part)

    def test_phone_only_submission_from_every_page_type_saves_the_lead(self):
        n = 0
        for path, lang, (page_product, page_brand, product, brand) in self.both_languages():
            with self.subTest(path=path):
                n += 1
                page = self.client.get(path)
                self.assertEqual(page.status_code, 200)
                data = read_form(page.content.decode()).data            # exactly what the untouched form would send
                self.assertEqual(data["source_page"], path)
                data["phone"] = f"05012345{n:02d}"
                ip = f"198.51.100.{n}"
                r = self.client.post("/quote/", data, REMOTE_ADDR=ip, HTTP_USER_AGENT=BROWSER)
                self.assertRedirects(r, f"{path}?sent=1#contact", fetch_redirect_response=False)
                saved = Lead.objects.get(phone=f"97150123 45{n:02d}".replace(" ", ""))
                self.assertEqual(saved.page_url, f"http://testserver{path}")
                self.assertEqual((saved.page_product, saved.page_brand), (page_product, page_brand))
                self.assertEqual((saved.product, saved.brand), (product, brand))    # preselected from the page
                self.assertEqual((saved.language, saved.ip, saved.user_agent), (lang, ip, BROWSER))
                self.assertEqual((saved.name, saved.notes, saved.quantity), ("", "", None))
                self.assertEqual((saved.customer_type, saved.emirate, saved.installation), ("contractor", "Dubai", False))
                self.assertEqual((saved.notification_status, saved.notified_at), ("pending", None))
                done = self.client.get(f"{path}?sent=1").content.decode()
                self.assertIn('class="notice ok"', done)
        self.assertEqual(Lead.objects.count(), 18)

    def test_phone_alone_with_nothing_else_at_all_is_enough(self):
        r = self.client.post("/quote/", {"phone": "٠٥٠١٢٣٤٥٦٧"})
        self.assertRedirects(r, "/?sent=1#contact", fetch_redirect_response=False)
        saved = Lead.objects.get()
        self.assertEqual((saved.phone, saved.customer_type, saved.emirate, saved.installation, saved.product),
                         ("971501234567", "", "", None, ""))

    def test_page_product_and_brand_come_from_the_server_not_from_the_request(self):
        forged = {"phone": "0501234501", "source_page": "/products/vrf/", "page_product": "chillers",
                  "page_brand": "daikin", "page_url": "https://evil.example/", "unit": "", "brand": ""}
        self.client.post("/quote/", forged, REMOTE_ADDR="198.51.100.1")
        saved = Lead.objects.get(phone="971501234501")
        self.assertEqual((saved.page_product, saved.page_brand, saved.page_url),
                         ("vrf", "", "http://testserver/products/vrf/"))
        self.assertEqual((saved.product, saved.brand), ("", ""))       # the customer cleared the selection: kept apart
        cases = {"/products/no-such-product/": ("", ""), "/brands/no-such-brand/": ("", ""),
                 "/products/vrf/../../admin/": ("", ""), "/ar/brands/carrier/": ("", "carrier")}
        for n, (source, expected) in enumerate(cases.items(), start=2):
            self.client.post("/quote/", {"phone": f"05012345{n:02d}", "source_page": source}, REMOTE_ADDR=f"198.51.100.{n}")
            saved = Lead.objects.get(phone=f"9715012345{n:02d}")
            self.assertEqual((saved.page_product, saved.page_brand), expected, source)
        for n, source in enumerate(("https://evil.example/x", "//evil.example/x", "javascript:alert(1)"), start=10):
            r = self.client.post("/quote/", {"phone": f"05012345{n}", "source_page": source}, REMOTE_ADDR=f"198.51.100.{n}")
            self.assertRedirects(r, "/?sent=1#contact", fetch_redirect_response=False)
            self.assertEqual(Lead.objects.get(phone=f"9715012345{n}").page_url, "http://testserver/")
        unpublished = ProductCategory.objects.get(slug="vrf")
        unpublished.unpublish()
        self.client.post("/quote/", {"phone": "0501234599", "source_page": "/products/vrf/"}, REMOTE_ADDR="198.51.100.99")
        self.assertEqual(Lead.objects.get(phone="971501234599").page_product, "")

    def test_attribution_and_codes_are_saved_with_the_lead(self):
        self.client.post("/quote/", {
            "phone": "0501234567", "source_page": "/brands/carrier/",
            "landing_url": "http://testserver/?utm_source=google&gclid=abc", "referrer": "https://www.google.com/",
            "utm_source": "google", "utm_medium": "cpc", "utm_campaign": "vrf-dubai", "utm_term": "vrf",
            "utm_content": "ad1", "gclid": "abc", "ref_code": "G7K2", "session_id": "abcdefgh12345678"})
        saved = Lead.objects.get()
        self.assertEqual((saved.landing_url, saved.referrer), ("http://testserver/?utm_source=google&gclid=abc", "https://www.google.com/"))
        self.assertEqual((saved.utm_source, saved.utm_medium, saved.utm_campaign, saved.utm_term, saved.utm_content, saved.gclid),
                         ("google", "cpc", "vrf-dubai", "vrf", "ad1", "abc"))
        self.assertEqual((saved.ref_code, saved.session_id), ("G7K2", "abcdefgh12345678"))
        self.assertIsInstance(saved.uuid, uuid.UUID)


# ---------------------------------------------------------------- refused requests
class FormMessagesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)
        ContactNumbers.objects.update(call_number="971500000002")

    def form_html(self, response):
        return response.content.decode().split('<form id="quote"')[1].split("</form>")[0]

    def test_a_refused_request_keeps_everything_the_visitor_typed(self):
        typed = {"phone": "12345", "name": "Ahmed <Al> Mansoori", "type": "company", "unit": "vrf", "brand": "carrier",
                 "qty": "many", "emirate": "Sharjah", "install": "yes", "notes": "Tower B, 14 floors.\nSecond line & more",
                 "source_page": "/contact/", "lang": "en"}
        r = self.client.post("/quote/", typed, follow=True)
        self.assertEqual(r.redirect_chain, [("/contact/?sent=0#contact", 302)])
        self.assertFalse(Lead.objects.exists())
        html = self.form_html(r)
        form = read_form('<form id="quote"' + html + "</form>")
        for name in ("phone", "name", "type", "unit", "brand", "qty", "emirate", "install"):
            self.assertEqual(form.data[name], typed[name], name)
        self.assertEqual(form.data["notes"], typed["notes"])
        self.assertIn("Ahmed &lt;Al&gt; Mansoori", html)                # escaped, never raw
        self.assertIn(MESSAGES["phone"]["en"], html)
        self.assertIn(MESSAGES["quantity"]["en"], html)
        self.assertIn('class="notice err" role="alert"', html)
        invalid = [a["name"] for tag, a in form.attrs if a.get("aria-invalid") == "true"]
        self.assertEqual(sorted(invalid), ["phone", "qty"])
        again = self.form_html(self.client.get("/contact/"))            # shown once, then the form is clean again
        self.assertNotIn("Mansoori", again)
        self.assertNotIn("notice err", again)

    def test_messages_are_in_the_language_of_the_form(self):
        r = self.client.post("/quote/", {"phone": "12", "notes": "www.spam.example", "lang": "ar", "source_page": "/ar/"}, follow=True)
        html = self.form_html(r)
        self.assertIn("يُرجى إدخال رقم هاتف متحرك صحيح، مثل 0501234567، "
                      "أو مع رمز الدولة مثل ‎+966501234567.", html)
        self.assertIn("يُرجى حذف الروابط الإلكترونية من الرسالة.", html)
        self.assertEqual(read_form('<form id="quote"' + html + "</form>").data["notes"], "www.spam.example")

    def test_refused_request_without_a_session_shows_the_general_message(self):
        html = self.form_html(self.client.get("/?sent=0"))
        self.assertIn("Please enter a phone number we can reach you on.", html)

    def test_honeypot_gets_a_fake_success_and_nothing_is_saved_or_sent(self):
        with override_settings(**WEBHOOK), mock.patch("core.leads.requests.post") as post, \
                self.captureOnCommitCallbacks(execute=True):
            r = self.client.post("/quote/", {"phone": "0501234567", "website": "https://spam.example", "source_page": "/"})
        self.assertRedirects(r, "/?sent=1#contact", fetch_redirect_response=False)   # looks exactly like success
        self.assertFalse(Lead.objects.exists())
        self.assertFalse(DuplicateAttempt.objects.exists())
        post.assert_not_called()
        hp = read_form(self.client.get("/").content.decode())
        field = [a for tag, a in hp.attrs if a.get("name") == "website"][0]
        self.assertEqual((field.get("tabindex"), field.get("autocomplete")), ("-1", "off"))
        self.assertIn('<label class="hp" aria-hidden="true">', self.client.get("/").content.decode())
        css = (settings.BASE_DIR / "static/css/additions.css").read_text()
        self.assertIn(".hp,", css)                                       # visually hidden


class DuplicateRuleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)
        ContactNumbers.objects.update(call_number="971500000002")

    def post(self, phone="0501234567", ip="198.51.100.7", source="/", lang="en", **data):
        return self.client.post("/quote/", {"phone": phone, "source_page": source, "lang": lang, **data}, REMOTE_ADDR=ip,
                                HTTP_USER_AGENT=BROWSER)

    def test_same_phone_within_the_hour_is_logged_not_saved(self):
        self.assertRedirects(self.post(name="First"), "/?sent=1#contact", fetch_redirect_response=False)
        first = Lead.objects.get()
        r = self.post(phone="+971 50 123 4567", ip="203.0.113.50", source="/products/vrf/", name="Second")   # other spelling, other IP
        self.assertRedirects(r, "/products/vrf/?sent=dup#contact", fetch_redirect_response=False)
        self.assertEqual(Lead.objects.count(), 1)
        self.assertEqual(Lead.objects.get().name, "First")
        attempt = DuplicateAttempt.objects.get()
        self.assertEqual((attempt.lead, attempt.phone, attempt.ip, attempt.page_url, attempt.user_agent),
                         (first, "971501234567", "203.0.113.50", "http://testserver/products/vrf/", BROWSER))
        self.post(phone="٠٥٠١٢٣٤٥٦٧")
        self.assertEqual((Lead.objects.count(), DuplicateAttempt.objects.count()), (1, 2))

    def test_duplicate_message_is_shown_with_working_whatsapp_and_call_buttons(self):
        english = ("We have already received your request, and our team will contact you shortly. You can submit a new "
                   "request in one hour, or reach us directly via WhatsApp or phone.")
        arabic = ("تم استلام طلبك سابقًا، وسيتواصل معك فريقنا قريبًا. يمكنك إرسال طلب جديد بعد ساعة، "
                  "أو التواصل معنا مباشرة عبر واتساب أو الهاتف.")
        self.post()
        for lang, source, text in (("en", "/", english), ("ar", "/ar/", arabic)):
            r = self.client.post("/quote/", {"phone": "0501234567", "source_page": source, "lang": lang},
                                 REMOTE_ADDR="198.51.100.7", follow=True)
            notice = r.content.decode().split('<form id="quote"')[1].split("</form>")[0].split('class="notice ok notice--actions"')[1].split("<label")[0]
            self.assertIn(f"<p>{text}</p>", notice)
            self.assertRegex(notice, r'<a class="btn btn-wa btn-sm" href="#contact" data-wa data-wa-text="[^"]+" rel="noopener">')
            self.assertIn('<a class="btn btn-outline btn-sm" href="tel:+971500000002" data-call>', notice)
            self.assertIn('data-wa-number="971541981593"', r.content.decode())   # the number the script builds the link from
        ContactNumbers.objects.update(whatsapp_enabled=False)
        notice = self.client.get("/?sent=dup").content.decode().split("notice--actions")[1].split("<label")[0]
        self.assertNotIn("data-wa", notice)                              # switched off site-wide: no WhatsApp button here either
        self.assertIn("data-call", notice)

    def test_a_new_request_is_accepted_after_an_hour(self):
        self.post()
        Lead.objects.update(created_at=timezone.now() - datetime.timedelta(minutes=59))
        self.assertIn("sent=dup", self.post()["Location"])
        Lead.objects.update(created_at=timezone.now() - datetime.timedelta(minutes=61))
        self.assertIn("sent=1", self.post()["Location"])
        self.assertEqual(Lead.objects.count(), 2)

    def test_the_rule_is_about_the_phone_never_about_the_ip(self):
        for n in range(4):                                               # one carrier address, four customers
            self.assertIn("sent=1", self.post(phone=f"050123456{n}")["Location"])
        self.assertEqual((Lead.objects.count(), DuplicateAttempt.objects.count()), (4, 0))

    def test_legacy_rows_with_other_spellings_do_not_break_the_rule(self):
        lead(phone="+971 50 123 4567", notification_status="legacy")     # stored before numbers were normalised
        self.assertIn("sent=1", self.post()["Location"])

    @override_settings(LEAD_MAX_PER_IP_HOUR=5)
    def test_sixth_request_from_one_ip_in_an_hour_is_refused(self):
        for n in range(5):
            self.assertIn("sent=1", self.post(phone=f"050123456{n}")["Location"])
        r = self.client.post("/quote/", {"phone": "0501234569", "name": "Sixth", "notes": "keep me", "source_page": "/",
                                         "lang": "en"}, REMOTE_ADDR="198.51.100.7", follow=True)
        self.assertEqual(r.redirect_chain, [("/?sent=limit#contact", 302)])
        self.assertEqual(Lead.objects.count(), 5)
        self.assertFalse(Lead.objects.filter(phone="971501234569").exists())
        html = r.content.decode().split('<form id="quote"')[1].split("</form>")[0]
        self.assertIn(MESSAGES["limit"]["en"], html)
        self.assertIn("data-call", html.split("notice--actions")[1].split("<label")[0])
        self.assertEqual(read_form('<form id="quote"' + html + "</form>").data["notes"], "keep me")
        self.assertIn("sent=1", self.post(phone="0501234569", ip="198.51.100.8")["Location"])    # another address is unaffected
        Lead.objects.filter(ip="198.51.100.7").update(created_at=timezone.now() - datetime.timedelta(minutes=61))
        self.assertIn("sent=1", self.post(phone="0501234560")["Location"])                       # and the hour passes

    @override_settings(LEAD_MAX_PER_IP_HOUR=5)
    def test_repeats_count_towards_the_ip_limit(self):
        self.post()
        for _ in range(4):
            self.assertIn("sent=dup", self.post()["Location"])
        self.assertIn("sent=limit", self.post()["Location"])
        self.assertIn("sent=limit", self.post(phone="0509999999")["Location"])
        self.assertEqual((Lead.objects.count(), DuplicateAttempt.objects.count()), (1, 4))       # the table cannot be flooded

    def test_limit_defaults_to_five(self):
        self.assertEqual(settings.LEAD_MAX_PER_IP_HOUR, 5)
        self.assertEqual(settings.LEAD_DUPLICATE_MINUTES, 60)


# ---------------------------------------------------------------- Turnstile
class TurnstileTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def answer(self, success, status=200):
        response = mock.Mock(status_code=status)
        response.json.return_value = {"success": success}
        response.raise_for_status.side_effect = None if status < 400 else RuntimeError("http error")
        return response

    def post(self, **data):
        return self.client.post("/quote/", {"phone": "0501234567", "name": "Sara", "notes": "two units", "source_page": "/",
                                            "lang": "en", **data}, REMOTE_ADDR="198.51.100.7")

    @override_settings(**TURNSTILE_ON)
    def test_failed_verification_refuses_the_request_and_keeps_the_values(self):
        with mock.patch("core.leads.requests.post", return_value=self.answer(False)) as verify:
            r = self.client.post("/quote/", {"phone": "0501234567", "name": "Sara", "source_page": "/", "lang": "ar",
                                             "cf-turnstile-response": "bad-token"}, REMOTE_ADDR="198.51.100.7", follow=True)
        self.assertEqual(r.redirect_chain, [("/?sent=0#contact", 302)])
        self.assertFalse(Lead.objects.exists())
        verify.assert_called_once()
        html = r.content.decode().split('<form id="quote"')[1].split("</form>")[0]
        self.assertIn("تعذّر إتمام التحقق الأمني. يُرجى المحاولة مرة أخرى.", html)
        self.assertEqual(read_form('<form id="quote"' + html + "</form>").data["name"], "Sara")

    @override_settings(**TURNSTILE_ON)
    def test_successful_verification_saves_the_lead(self):
        with mock.patch("core.leads.requests.post", return_value=self.answer(True)) as verify:
            r = self.post(**{"cf-turnstile-response": "good-token"})
        self.assertRedirects(r, "/?sent=1#contact", fetch_redirect_response=False)
        self.assertEqual(Lead.objects.count(), 1)
        (url,), kwargs = verify.call_args
        self.assertEqual(url, "https://challenges.cloudflare.com/turnstile/v0/siteverify")
        self.assertEqual(kwargs["data"], {"secret": TURNSTILE_ON["TURNSTILE_SECRET_KEY"], "response": "good-token",
                                          "remoteip": "198.51.100.7"})
        self.assertEqual(kwargs["timeout"], (3.05, 10))                  # bounded

    @override_settings(**TURNSTILE_ON)
    def test_every_doubt_fails_closed(self):
        with mock.patch("core.leads.requests.post") as verify:
            self.post()                                                  # no token at all: not even asked
            verify.assert_not_called()
            verify.side_effect = ConnectionError("cloudflare unreachable")
            with self.assertLogs("core.leads", level="ERROR"):
                self.post(**{"cf-turnstile-response": "t"})
            verify.side_effect = None
            verify.return_value = self.answer(True, status=500)
            with self.assertLogs("core.leads", level="ERROR"):
                self.post(**{"cf-turnstile-response": "t"})
            verify.return_value = self.answer("true")                    # only a real true counts
            self.post(**{"cf-turnstile-response": "t"})
        self.assertFalse(Lead.objects.exists())

    def test_missing_keys_refuse_every_request(self):
        for keys in ({"TURNSTILE_SITE_KEY": "", "TURNSTILE_SECRET_KEY": ""},
                     {"TURNSTILE_SITE_KEY": "1x00000000000000000000AA", "TURNSTILE_SECRET_KEY": ""},
                     {"TURNSTILE_SITE_KEY": "", "TURNSTILE_SECRET_KEY": "1x0000000000000000000000000000000AA"}):
            with override_settings(TURNSTILE_BYPASS=False, **keys), mock.patch("core.leads.requests.post") as verify, \
                    self.assertLogs("core.leads", level="ERROR"):
                r = self.post(**{"cf-turnstile-response": "anything"})
                verify.assert_not_called()
            self.assertIn("sent=0", r["Location"])
        self.assertFalse(Lead.objects.exists())

    def test_widget_is_on_the_form_with_the_site_key_and_loads_lazily(self):
        with override_settings(**TURNSTILE_ON):
            for path, lang in (("/", "en"), ("/ar/products/vrf/", "ar")):
                html = self.client.get(path).content.decode()
                form = html.split('<form id="quote"')[1].split("</form>")[0]
                self.assertIn(f'<div class="cf-turnstile" data-sitekey="1x00000000000000000000AA" data-language="{lang}"', form)
                self.assertIn('data-turnstile-src="https://challenges.cloudflare.com/turnstile/v0/api.js"', html)
                self.assertNotIn('<script src="https://challenges.cloudflare.com', html)     # not requested until the visitor nears the form
                self.assertNotIn(TURNSTILE_ON["TURNSTILE_SECRET_KEY"], html)
        html = self.client.get("/").content.decode()                     # the test bypass: no widget is drawn
        self.assertNotIn("cf-turnstile", html)
        self.assertNotIn("challenges.cloudflare.com", html)

    def test_bypass_is_impossible_outside_debug(self):
        def bypass(**env):
            clean = {k: v for k, v in os.environ.items() if not k.startswith("TURNSTILE")}
            out = subprocess.run(
                [sys.executable, "-c", "import django;from django.conf import settings;django.setup();"
                                       "print(settings.TURNSTILE_BYPASS)"],
                env={**clean, "DJANGO_SETTINGS_MODULE": "opal.settings", "SECRET_KEY": "x", **env},
                cwd=settings.BASE_DIR, capture_output=True, text=True, check=True)
            return out.stdout.strip().splitlines()[-1]
        self.assertEqual(bypass(DEBUG="0", TURNSTILE_BYPASS="1"), "False")    # production: the switch is ignored
        self.assertEqual(bypass(DEBUG="0"), "False")
        self.assertEqual(bypass(DEBUG="1"), "False")                           # debug alone is not a bypass
        self.assertEqual(bypass(DEBUG="1", TURNSTILE_BYPASS="1"), "True")      # local work, asked for by name
        self.assertTrue(settings.TURNSTILE_BYPASS)                             # this test run


# ---------------------------------------------------------------- n8n notification
def fake_answer(status=200):
    response = mock.Mock(status_code=status)
    response.raise_for_status.side_effect = None if status < 400 else RuntimeError(f"HTTP {status}")
    return response


@override_settings(**WEBHOOK)
class WebhookTests(TestCase):
    def test_delivery_is_signed_keyed_and_marks_the_lead_sent(self):
        saved = lead(name="سارة", notes="Line one\nLine two", product="vrf", brand="carrier", page_product="vrf",
                     quantity=4, installation=True, utm_source="google", ref_code="G7K2", ip="198.51.100.7",
                     user_agent=BROWSER, page_url="https://new.opal-galaxy.com/products/vrf/")
        with mock.patch("core.leads.requests.post", return_value=fake_answer()) as post:
            self.assertTrue(leads.deliver(saved.pk))
        (url,), kwargs = post.call_args
        self.assertEqual(url, WEBHOOK["N8N_LEAD_WEBHOOK_URL"])
        body, headers = kwargs["data"], kwargs["headers"]
        expected = hmac.new(b"shared-secret", body, hashlib.sha256).hexdigest()
        self.assertEqual(headers["X-Opal-Signature"], f"sha256={expected}")       # over the exact bytes sent
        self.assertEqual(headers["Idempotency-Key"], str(saved.uuid))
        self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(kwargs["timeout"], (3.05, 10))
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual((payload["id"], payload["phone"], payload["name"], payload["product"], payload["brand"]),
                         (str(saved.uuid), "971501234567", "سارة", "vrf", "carrier"))
        self.assertEqual((payload["page_product"], payload["quantity"], payload["installation"], payload["utm_source"],
                          payload["ref_code"], payload["page_url"]),
                         ("vrf", 4, True, "google", "G7K2", "https://new.opal-galaxy.com/products/vrf/"))
        for private in ("ip", "user_agent"):
            self.assertNotIn(private, payload)
        self.assertNotIn("shared-secret", body.decode())
        saved.refresh_from_db()
        self.assertEqual(saved.notification_status, "sent")
        self.assertLess(abs((timezone.now() - saved.notified_at).total_seconds()), 30)

    def test_the_key_is_the_same_on_every_attempt(self):
        saved = lead()
        keys = []
        with mock.patch("core.leads.requests.post", side_effect=[ConnectionError("down"), fake_answer(502), fake_answer()]) as post, \
                self.assertLogs("core.leads", level="ERROR"):
            for _ in range(3):
                leads.deliver(saved.pk)
                keys.append(post.call_args.kwargs["headers"]["Idempotency-Key"])
        self.assertEqual(keys, [str(saved.uuid)] * 3)

    def test_a_failing_webhook_keeps_the_lead_pending(self):
        saved = lead()
        for failure in (ConnectionError("no route"), TimeoutError("slow"), fake_answer(500), fake_answer(404)):
            kwargs = {"side_effect": failure} if isinstance(failure, Exception) else {"return_value": failure}
            with mock.patch("core.leads.requests.post", **kwargs), self.assertLogs("core.leads", level="ERROR") as logs:
                self.assertFalse(leads.deliver(saved.pk))
            self.assertNotIn("n8n.example", " ".join(logs.output))       # the address stays out of the log
            self.assertNotIn("shared-secret", " ".join(logs.output))
            saved.refresh_from_db()
            self.assertEqual((saved.notification_status, saved.notified_at), ("pending", None))
        self.assertEqual(Lead.objects.count(), 1)

    def test_sent_and_legacy_leads_are_never_sent(self):
        done = lead(notification_status="sent", notified_at=timezone.now())
        old = lead(phone="971501234568", notification_status="legacy")
        with mock.patch("core.leads.requests.post", return_value=fake_answer()) as post:
            self.assertFalse(leads.deliver(done.pk))
            self.assertFalse(leads.deliver(old.pk))
            self.assertFalse(leads.deliver(999999))
        post.assert_not_called()
        old.refresh_from_db()
        self.assertEqual((old.notification_status, old.notified_at), ("legacy", None))

    def test_nothing_is_sent_without_both_the_address_and_the_secret(self):
        saved = lead()
        for missing in ({"N8N_LEAD_WEBHOOK_URL": ""}, {"N8N_WEBHOOK_SECRET": ""}):
            with override_settings(**missing), mock.patch("core.leads.requests.post") as post:
                self.assertFalse(leads.deliver(saved.pk))
                post.assert_not_called()
        saved.refresh_from_db()
        self.assertEqual(saved.notification_status, "pending")           # waits for the configuration, is not lost

    def test_form_sends_only_after_the_lead_is_committed(self):
        with mock.patch("core.leads.threading.Thread") as thread, mock.patch("core.leads.requests.post") as post:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                r = self.client.post("/quote/", {"phone": "0501234567", "source_page": "/"})
                self.assertEqual(Lead.objects.count(), 1)
                thread.assert_not_called()                               # saved, but nothing sent inside the transaction
                post.assert_not_called()
            self.assertEqual(len(callbacks), 1)
            callbacks[0]()                                               # the commit
            thread.assert_called_once()
            self.assertEqual(thread.call_args.kwargs["args"], (Lead.objects.get().pk,))
            thread.return_value.start.assert_called_once()
        self.assertIn("sent=1", r["Location"])

    def test_a_webhook_failure_never_reaches_the_visitor(self):
        class Inline:   # run the "thread" at once, in this test's own transaction
            def __init__(self, target, args, daemon):
                self.run = lambda: leads.deliver(*args)

            def start(self):
                self.run()
        with mock.patch("core.leads.threading.Thread", Inline), \
                mock.patch("core.leads.requests.post", side_effect=ConnectionError("n8n is down")) as post, \
                self.assertLogs("core.leads", level="ERROR"), self.captureOnCommitCallbacks(execute=True):
            r = self.client.post("/quote/", {"phone": "0501234567", "name": "Kept", "source_page": "/"})
        self.assertRedirects(r, "/?sent=1#contact", fetch_redirect_response=False)
        post.assert_called_once()
        saved = Lead.objects.get()
        self.assertEqual((saved.name, saved.notification_status, saved.notified_at), ("Kept", "pending", None))

    def test_duplicates_refusals_and_clicks_send_nothing(self):
        with mock.patch("core.leads.threading.Thread") as thread:
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post("/quote/", {"phone": "0501234567", "source_page": "/"})
            self.assertEqual(thread.call_count, 1)
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                self.client.post("/quote/", {"phone": "0501234567", "source_page": "/"})          # duplicate
                self.client.post("/quote/", {"phone": "12", "source_page": "/"})                  # invalid
                self.client.post("/api/click-log/", {"channel": "whatsapp", "ref_code": "G7K2",
                                                     "session_id": "abcdefgh12345678"},
                                 HTTP_ORIGIN="http://testserver", HTTP_USER_AGENT=BROWSER)
            self.assertEqual((len(callbacks), thread.call_count), (0, 1))
        self.assertEqual(DuplicateAttempt.objects.count(), 1)
        self.assertEqual(ClickLog.objects.count(), 1)


@override_settings(**WEBHOOK)
class ResendCommandTests(TestCase):
    def run_command(self):
        out = StringIO()
        call_command("resend_unnotified_leads", stdout=out)
        return out.getvalue()

    def test_sends_every_pending_lead_once_and_only_those(self):
        pending = [lead(phone=f"97150123456{n}", created_at=timezone.now() - datetime.timedelta(hours=n)) for n in range(3)]
        sent_at = timezone.now() - datetime.timedelta(days=1)
        done = lead(phone="971501234570", notification_status="sent", notified_at=sent_at)
        old = lead(phone="971501234571", notification_status="legacy", forwarded=True)
        with mock.patch("core.leads.requests.post", return_value=fake_answer()) as post:
            output = self.run_command()
            self.assertEqual(post.call_count, 3)
            keys = [call.kwargs["headers"]["Idempotency-Key"] for call in post.call_args_list]
            self.assertEqual(keys, [str(l.uuid) for l in reversed(pending)])     # oldest first
            self.assertIn("Pending leads: 3. Sent: 3.", output)
            again = self.run_command()                                           # idempotent: nothing left to send
            self.assertEqual(post.call_count, 3)
            self.assertIn("Pending leads: 0. Sent: 0.", again)
        self.assertEqual(Lead.objects.filter(notification_status="sent", notified_at__isnull=False).count(), 4)
        done.refresh_from_db()
        old.refresh_from_db()
        self.assertEqual(done.notified_at, sent_at)                              # untouched
        self.assertEqual((old.notification_status, old.notified_at), ("legacy", None))

    def test_failures_stay_pending_for_the_next_run(self):
        first, second = lead(phone="971501234561"), lead(phone="971501234562")
        with mock.patch("core.leads.requests.post", side_effect=[ConnectionError("down"), fake_answer()]), \
                self.assertLogs("core.leads", level="ERROR"):
            output = self.run_command()
        self.assertIn("Pending leads: 2. Sent: 1. Left for the next run: 1.", output)
        self.assertEqual(Lead.objects.filter(notification_status="pending").count(), 1)
        with mock.patch("core.leads.requests.post", return_value=fake_answer()) as post:
            self.run_command()
            self.assertEqual(post.call_count, 1)
        self.assertFalse(Lead.objects.filter(notification_status="pending").exists())

    def test_without_configuration_it_sends_nothing_and_says_so(self):
        lead()
        with override_settings(N8N_LEAD_WEBHOOK_URL=""), mock.patch("core.leads.requests.post") as post:
            self.assertIn("nothing sent", self.run_command())
            post.assert_not_called()
        self.assertEqual(Lead.objects.get().notification_status, "pending")


class ConcurrencyTests(TransactionTestCase):
    """Real, separate database transactions: what the locks are for."""

    def in_threads(self, count, work):
        barrier, results, errors = threading.Barrier(count), [None] * count, []

        def run(index):
            try:
                barrier.wait(timeout=10)
                results[index] = work(index)
            except Exception as error:  # noqa: BLE001
                errors.append(error)
            finally:
                connections.close_all()
        threads = [threading.Thread(target=run, args=(i,)) for i in range(count)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        self.assertEqual(errors, [])
        return results

    def test_same_phone_sent_at_the_same_moment_becomes_one_lead(self):
        spellings = ["0501234567", "+971501234567", "٠٥٠١٢٣٤٥٦٧", "971501234567", "050 123 4567", "00971501234567"]

        def send(i):
            return Client().post("/quote/", {"phone": spellings[i], "source_page": "/"}, REMOTE_ADDR=f"198.51.100.{i + 1}")["Location"]
        outcomes = self.in_threads(6, send)
        self.assertEqual(Lead.objects.count(), 1)
        self.assertEqual(DuplicateAttempt.objects.count(), 5)
        self.assertEqual(sorted(o.split("sent=")[1].split("#")[0] for o in outcomes), ["1"] + ["dup"] * 5)

    @override_settings(LEAD_MAX_PER_IP_HOUR=5)
    def test_ip_limit_holds_when_requests_arrive_together(self):
        def send(i):
            return Client().post("/quote/", {"phone": f"05012345{i:02d}", "source_page": "/"}, REMOTE_ADDR="198.51.100.7")["Location"]
        outcomes = self.in_threads(10, send)
        self.assertEqual(Lead.objects.count(), 5)
        self.assertEqual(sum("sent=limit" in o for o in outcomes), 5)

    @override_settings(**WEBHOOK)
    def test_webhook_and_resend_command_never_send_the_same_lead_twice(self):
        saved = lead()
        sending, release, calls = threading.Event(), threading.Event(), []

        def slow_post(*args, **kwargs):          # the first sender is still waiting for n8n...
            calls.append(kwargs["headers"]["Idempotency-Key"])
            sending.set()
            release.wait(timeout=20)
            return fake_answer()

        def first_sender():
            try:
                leads.deliver(saved.pk)
            finally:
                connections.close_all()
        with mock.patch("core.leads.requests.post", side_effect=slow_post):
            thread = threading.Thread(target=first_sender)
            thread.start()
            self.assertTrue(sending.wait(timeout=20))
            self.assertFalse(leads.deliver(saved.pk))                    # ...when the cron comes by: the row is locked, skipped
            out = StringIO()
            call_command("resend_unnotified_leads", stdout=out)
            self.assertIn("Sent: 0.", out.getvalue())
            release.set()
            thread.join(timeout=30)
            self.assertFalse(leads.deliver(saved.pk))                    # and afterwards it is already sent
        self.assertEqual(calls, [str(saved.uuid)])
        saved.refresh_from_db()
        self.assertEqual(saved.notification_status, "sent")


# ---------------------------------------------------------------- migration and admin
class LeadMigrationTests(TransactionTestCase):
    """core 0016: QuoteRequest rows all survive as legacy leads."""

    def migrate(self, target):
        from django.db.migrations.executor import MigrationExecutor
        executor = MigrationExecutor(connection)
        executor.migrate([("core", target)])
        return MigrationExecutor(connection).loader.project_state([("core", target)]).apps

    def tearDown(self):
        call_command("migrate", verbosity=0)

    def test_old_requests_are_kept_as_legacy_without_invented_timestamps(self):
        old_apps = self.migrate("0015_contact_numbers_data")
        QuoteRequest = old_apps.get_model("core", "QuoteRequest")
        first = QuoteRequest.objects.create(name="Forwarded", phone="+971 50 111 2222", customer_type="contractor",
                                            product="vrf", brand="carrier", quantity=3, emirate="Dubai", installation=True,
                                            notes="old note", language="ar", source_page="/ar/products/vrf/", forwarded=True)
        second = QuoteRequest.objects.create(phone="0501112223", forwarded=False)
        created = {first.pk: first.created, second.pk: second.created}
        new_apps = self.migrate("0016_lead")
        NewLead = new_apps.get_model("core", "Lead")
        self.assertEqual(NewLead.objects.count(), 2)
        a, b = NewLead.objects.get(pk=first.pk), NewLead.objects.get(pk=second.pk)
        self.assertEqual((a.name, a.phone, a.customer_type, a.product, a.brand, a.quantity, a.emirate, a.installation,
                          a.notes, a.language, a.page_url, a.forwarded),
                         ("Forwarded", "+971 50 111 2222", "contractor", "vrf", "carrier", 3, "Dubai", True, "old note",
                          "ar", "/ar/products/vrf/", True))
        self.assertEqual((b.phone, b.forwarded, b.installation), ("0501112223", False, False))
        for row in (a, b):
            self.assertEqual((row.notification_status, row.notified_at), ("legacy", None))
            self.assertEqual(row.created_at, created[row.pk])
            self.assertIsNotNone(row.uuid)
        self.assertNotEqual(a.uuid, b.uuid)
        with override_settings(**WEBHOOK), mock.patch("core.leads.requests.post") as post:
            call_command("resend_unnotified_leads", stdout=StringIO())
            post.assert_not_called()                                     # history is never sent
        self.assertIn("view_lead", Group.objects.get(name="Admin").permissions.values_list("codename", flat=True))


class LeadAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin, cls.editor, cls.root = staff("opal-admin", "Admin"), staff("opal-editor", "Editors"), staff("root", superuser=True)
        now = timezone.now()
        rows = [("Asma", "971501111111", "google", "cpc", "vrf-dubai", "pending", 0),
                ("Bilal", "971502222222", "google", "cpc", "chillers", "sent", 1),
                ("Dana", "971503333333", "facebook", "paid", "summer", "sent", 3),
                ("Eyad", "971504444444", "", "", "", "legacy", 40)]
        for name, phone, source, medium, campaign, status, days in rows:
            lead(name=name, phone=phone, utm_source=source, utm_medium=medium, utm_campaign=campaign,
                 notification_status=status, created_at=now - datetime.timedelta(days=days), ip="198.51.100.7",
                 product="vrf", notes="Note of " + name)

    def names(self, query=""):
        html = self.client.get(reverse("leads:index") + query).content.decode()
        return {n for n in ("Asma", "Bilal", "Dana", "Eyad") if n in html}

    def test_listing_is_for_the_admin_group_and_replaces_quote_requests(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.names(), {"Asma", "Bilal", "Dana", "Eyad"})
        home = self.client.get(reverse("wagtailadmin_home")).content.decode()
        self.assertIn(reverse("leads:index"), home)
        self.assertNotIn("Quote requests", home)
        with self.assertRaises(NoReverseMatch):
            reverse("wagtailsnippets_core_quoterequest:list")
        self.client.force_login(self.editor)
        self.assertNotEqual(self.client.get(reverse("leads:index")).status_code, 200)

    def test_filters_by_date_status_and_source(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.names("?notification_status=sent"), {"Bilal", "Dana"})
        self.assertEqual(self.names("?utm_source=goog"), {"Asma", "Bilal"})
        self.assertEqual(self.names("?utm_medium=paid"), {"Dana"})
        self.assertEqual(self.names("?utm_campaign=chill"), {"Bilal"})
        day = timezone.localdate()
        since = (day - datetime.timedelta(days=2)).isoformat()
        self.assertEqual(self.names(f"?created_at_from={since}&created_at_to={day.isoformat()}"), {"Asma", "Bilal"})
        self.assertEqual(self.names(f"?created_at_to={(day - datetime.timedelta(days=30)).isoformat()}"), {"Eyad"})

    def test_csv_export_follows_the_filters(self):
        self.client.force_login(self.admin)
        r = self.client.get(reverse("leads:index") + "?export=csv&utm_source=google")
        self.assertIn("text/csv", r["Content-Type"])
        self.assertIn("opal-leads", r["Content-Disposition"])
        body = b"".join(r.streaming_content).decode() if r.streaming else r.content.decode()
        rows = list(csv.reader(io.StringIO(body)))
        self.assertEqual(len(rows), 3)
        flat = " ".join(" ".join(row) for row in rows[1:])
        for text in ("Asma", "Bilal", "971501111111", "vrf-dubai", "Note of Asma", "198.51.100.7"):
            self.assertIn(text, flat)
        self.assertNotIn("Dana", flat)

    def test_a_lead_can_be_inspected_but_never_changed_in_the_admin(self):
        row = Lead.objects.get(name="Asma")
        for user in (self.admin, self.root):
            self.client.force_login(user)
            self.assertContains(self.client.get(reverse("leads:inspect", args=[row.pk])), "Note of Asma")
            for name, args in (("add", []), ("edit", [row.pk]), ("delete", [row.pk])):
                url = reverse(f"leads:{name}", args=args)
                self.assertNotEqual(self.client.get(url).status_code, 200, (user.username, name))
                self.client.post(url, {"phone": "971509999999", "name": "Changed"})
        self.assertEqual(Lead.objects.count(), 4)
        self.assertFalse(Lead.objects.filter(name="Changed").exists())


class DocumentationTests(SimpleTestCase):
    def test_every_new_setting_is_in_the_example_file_and_the_readme(self):
        example = (settings.BASE_DIR / ".env.example").read_text()
        readme = (settings.BASE_DIR / "README.md").read_text()
        for name in ("N8N_LEAD_WEBHOOK_URL", "N8N_WEBHOOK_SECRET", "TURNSTILE_SITE_KEY", "TURNSTILE_SECRET_KEY",
                     "TURNSTILE_BYPASS", "LEAD_MAX_PER_IP_HOUR", "CLICK_LOG_MAX_PER_IP_HOUR", "TRUSTED_PROXY_IPS"):
            self.assertIn(name, example)
            self.assertIn(name, readme)
        for line in example.splitlines():                                # names only: no value that could be a secret
            if line.startswith(("N8N_", "TURNSTILE_")):
                self.assertTrue(line.endswith("="), line)
        for text in ("CRON_TZ=Asia/Dubai 0 7-23 * * *", "resend_unnotified_leads", "Idempotency-Key", "X-Opal-Signature",
                     "1x00000000000000000000AA", "/api/click-log/", "Purge"):
            self.assertIn(text, readme)
        self.assertNotIn("N8N_QUOTE_WEBHOOK", example)
