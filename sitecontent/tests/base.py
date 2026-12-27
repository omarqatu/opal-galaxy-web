"""Synthetic fixtures for Content MCP tests.

Every brand, category, model number and capacity here is FICTIONAL and TEST-ONLY ("TST", "ZX-",
"Testbrand"); none of it is Opal Galaxy content or a real manufacturer's data.
"""
from __future__ import annotations

import datetime
import json

from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase, override_settings
from wagtail.models import GroupPagePermission, Page, Site

from catalog.models import Brand, KnowItem, ProductCategory, Supply
from core.models import ContactNumbers, ContentPage, FaqItem, HomePage, ServicePage, WorkingHours
from sitemcp.oauth import AccessToken, OAuthClient

BASE = "https://new.opal-galaxy.com"
CONTENT_ON = dict(OPAL_MCP_CONTENT_ENABLED=True, SITE_BASE_URL=BASE, ALLOWED_HOSTS=["*"])
ALL_CONTENT = "content:read content:write content:publish content:restore"


def perm(label):
    app, codename = label.split(".")
    return Permission.objects.get(content_type__app_label=app, codename=codename)


class Fixture:
    """Builds the synthetic site. Usable from TestCase.setUpTestData and TransactionTestCase."""

    @classmethod
    def build(cls, target, *, n_brands=3, n_categories=2):
        root = Page.get_first_root_node()
        home = HomePage(title="Test home", slug="test-home", hero_title_en="TEST *hero*",
                        seo_title_en="Test SEO", seo_title_ar="", meta_description_en="",
                        faq_title_en="FAQ", faq_title_ar="الأسئلة")
        root.add_child(instance=home)
        home.save_revision().publish()
        Site.objects.update_or_create(is_default_site=True, defaults={
            "hostname": "localhost", "root_page": home, "site_name": "Test"})
        faq_page = ContentPage(title="FAQ", slug="faq", kind="faq", title_en="FAQ (test)",
                               title_ar="الأسئلة (اختبار)")
        home.add_child(instance=faq_page)
        faq_page.save_revision().publish()
        privacy = ContentPage(title="Privacy", slug="privacy", kind="text",
                              title_en="Privacy (test)")
        home.add_child(instance=privacy)
        service = ServicePage(title="Maintenance", slug="maintenance", title_en="Maintenance",
                              title_ar="الصيانة", lead_en="Lead", lead_ar="مقدمة")
        home.add_child(instance=service)
        service.save_revision().publish()
        home = HomePage.objects.get(pk=home.pk)
        target.home, target.faq_page, target.privacy, target.service = (
            home, faq_page, privacy, service)

        # FAQs, created as the published content of the home page.
        target.faqs = []
        for n in range(3):
            target.faqs.append(FaqItem.objects.create(
                page=home, sort_order=n, question_en=f"Test question {n}?",
                question_ar=f"سؤال اختبار {n}؟", answer_en=f"Test answer {n}.",
                answer_ar=f"إجابة اختبار {n}.", featured=(n == 0)))
        HomePage.objects.get(pk=home.pk).save_revision().publish()

        target.brands = [Brand.objects.create(slug=f"testbrand{n}", name=f"Testbrand{n}",
                                              sort_order=n, line_en=f"Line {n}")
                         for n in range(n_brands)]
        target.categories = []
        for c in range(n_categories):
            cat = ProductCategory.objects.create(slug=f"tst-cat{c}", name_en=f"TST Category {c}",
                                                 name_ar=f"فئة اختبار {c}", sort_order=c,
                                                 capacity_range="9,000 – 24,000 BTU")
            KnowItem.objects.create(category=cat, title_en="Know", title_ar="معلومة",
                                    text_en="Text", text_ar="نص")
            for n, brand in enumerate(target.brands):
                Supply.objects.create(
                    category=cat, brand=brand, sort_order=n,
                    models_text=f"Outdoor: ZX{c}{n}00A · ZX{c}{n}01A · Indoor: ZI{c}{n}00",
                    specs="9,000 – 24,000 BTU/h\nR32 · Inverter", pending=False,
                    source="TEST catalogue p.1", source_type="manufacturer_catalogue")
            ProductCategory.objects.get(pk=cat.pk).save_revision().publish()
            target.categories.append(ProductCategory.objects.get(pk=cat.pk))
        target.cat = target.categories[0]
        target.supply = Supply.objects.get(category=target.cat, brand=target.brands[0])
        target.sibling = Supply.objects.get(category=target.cat, brand=target.brands[1])

        contact = ContactNumbers.for_site(Site.objects.get(is_default_site=True))
        contact.call_number = "971500000000"
        contact.hours_short_en = "Sat – Thu 8:00 – 18:00"
        contact.hours_short_ar = "السبت – الخميس 8:00 – 18:00"
        contact.save()
        for day in range(6):
            WorkingHours.objects.create(settings=contact, weekday=day,
                                        opens_at=datetime.time(8), closes_at=datetime.time(18))
        WorkingHours.objects.create(settings=contact, weekday=6, is_closed=True)
        target.contact = ContactNumbers.objects.get(pk=contact.pk)

        # Accounts: ordinary, non-superuser, each with exactly its role.
        def user(name, perms=(), page_publish=False):
            u = User.objects.create_user(name, password="x")
            for p in perms:
                u.user_permissions.add(perm(p))
            if page_publish:
                group, _ = Group.objects.get_or_create(name="Test page publishers")
                for codename in ("change_page", "publish_page"):
                    GroupPagePermission.objects.get_or_create(
                        group=group, page=home,
                        permission=Permission.objects.get(codename=codename,
                                                          content_type__app_label="wagtailcore"))
                u.groups.add(group)
            return User.objects.get(pk=u.pk)

        target.nobody = user("nobody")
        target.viewer = user("viewer", ["sitecontent.view_content", "wagtailadmin.access_admin"])
        target.editor = user("aieditor", ["sitecontent.view_content",
                                          "sitecontent.propose_content",
                                          "wagtailadmin.access_admin"])
        publisher_perms = ["sitecontent.view_content", "sitecontent.propose_content",
                           "sitecontent.publish_content", "catalog.change_productcategory",
                           "catalog.publish_productcategory", "catalog.change_brand",
                           "core.change_contactnumbers", "wagtailadmin.access_admin"]
        target.publisher = user("publisher", publisher_perms, page_publish=True)
        target.restorer = user("restorer", publisher_perms + ["sitecontent.restore_content"],
                               page_publish=True)
        target.other_publisher = user("publisher2", publisher_perms, page_publish=True)
        target.oauth_client, _ = OAuthClient.register(
            name="Claude", redirect_uris=["https://claude.ai/api/mcp/auth_callback"])
        target.other_client, _ = OAuthClient.register(
            name="ChatGPT", redirect_uris=["https://chatgpt.com/connector/oauth/x"])


@override_settings(**CONTENT_ON)
class ContentTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        Fixture.build(cls)

    # ------------------------------------------------------------ helpers
    def token(self, user, scope=f"gallery:read gallery:write {ALL_CONTENT}", client=None):
        _token, access, _ = AccessToken.issue(client=client or self.oauth_client, user=user,
                                              scope=scope, audience=f"{BASE}/mcp")
        return access

    def rpc(self, method, params=None, *, access):
        body = {"jsonrpc": "2.0", "id": 1, "method": method}
        if params is not None:
            body["params"] = params
        return self.client.post("/mcp", data=json.dumps(body), content_type="application/json",
                                HTTP_ACCEPT="application/json, text/event-stream",
                                HTTP_MCP_PROTOCOL_VERSION="2025-06-18",
                                HTTP_AUTHORIZATION=f"Bearer {access}")

    def call(self, access, name, **arguments):
        response = self.rpc("tools/call", {"name": name, "arguments": arguments}, access=access)
        return response

    def ok(self, access, name, **arguments):
        response = self.call(access, name, **arguments)
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()["result"]
        self.assertFalse(result.get("isError"), result)
        return result["structuredContent"]

    def fails(self, access, name, **arguments) -> str:
        response = self.call(access, name, **arguments)
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()["result"]
        self.assertTrue(result.get("isError"), result)
        return result["content"][0]["text"]
