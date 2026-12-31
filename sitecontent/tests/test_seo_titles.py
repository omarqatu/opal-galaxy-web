"""seo_title_en / seo_title_ar of brands, categories and service pages through the MCP tools."""
from __future__ import annotations

import re

from catalog.models import Brand, ProductCategory
from core.models import ServicePage
from sitecontent import audit
from sitecontent.tests.base import ContentTestCase

EN, AR = "Complete test title", "عنوان اختبار كامل"


class SeoTitleToolTests(ContentTestCase):
    def setUp(self):
        self.access = self.token(self.restorer)
        self.targets = {
            "brand:testbrand0": "/brands/testbrand0/",
            "category:tst-cat0": "/products/tst-cat0/",
            f"page:{self.service.pk}": "/maintenance/",
        }

    def title(self, path):
        return re.search(r"<title>(.*?)</title>", self.client.get(path).content.decode(), re.S)[1]

    def titles(self):
        return {p: self.title(p) for path in self.targets.values() for p in (path, "/ar" + path)}

    def propose(self, values):
        batch = self.ok(self.access, "opal_content_create_batch", title="TEST SEO")["batch_id"]
        self.ok(self.access, "opal_content_propose_changes", batch_id=batch, changes=[
            {"resource_id": rid, "values": values} for rid in self.targets])
        return batch

    def publish(self, batch):
        summary = self.ok(self.access, "opal_content_prepare_publication", batch_id=batch)
        args = dict(operation_id=summary["operation_id"],
                    confirmation_reference=summary["confirmation_reference"])
        self.ok(self.access, "opal_content_publish", **args)
        return summary["operation_id"]

    def test_get_and_capabilities_show_the_fields(self):
        for rid in self.targets:
            live = self.ok(self.access, "opal_content_get", resource_id=rid)["live_values"]
            self.assertEqual((live["seo_title_en"], live["seo_title_ar"]), ("", ""))
        rows = self.ok(self.access, "opal_content_capabilities")
        self.assertIn("seo_title_ar", str(rows))

    def test_validate_accepts_and_refuses_without_saving(self):
        for rid in self.targets:
            good = self.ok(self.access, "opal_content_validate", resource_id=rid,
                           values={"seo_title_en": EN, "seo_title_ar": AR})
            self.assertTrue(good["structure_valid"], good)
            self.assertEqual(good["canonical_values"], {"seo_title_en": EN, "seo_title_ar": AR})
            self.assertFalse(good["saved"])
            for bad, reason in (("x" * 161, "the limit is 160"), ("<b>x</b>", "HTML is not allowed")):
                answer = self.ok(self.access, "opal_content_validate", resource_id=rid,
                                 values={"seo_title_en": bad})
                self.assertFalse(answer["structure_valid"])
                self.assertIn(reason, answer["structure_error"])
        self.assertFalse(Brand.objects.exclude(seo_title_en="").exists())

    def test_nothing_changes_until_publication_then_the_titles_do(self):
        before = self.titles()
        batch = self.propose({"seo_title_en": EN, "seo_title_ar": AR})
        summary = self.ok(self.access, "opal_content_prepare_publication", batch_id=batch)
        self.assertEqual(self.titles(), before)
        self.fails(self.access, "opal_content_publish", operation_id=summary["operation_id"],
                   confirmation_reference="WRONG")
        self.assertEqual(self.titles(), before)
        self.ok(self.access, "opal_content_publish", operation_id=summary["operation_id"],
                confirmation_reference=summary["confirmation_reference"])
        self.assertEqual(self.titles(), {p: AR if p.startswith("/ar/") else EN for p in before})
        report = audit.audit_publication(self.restorer, operation_id=summary["operation_id"])
        self.assertTrue(report["all_application_checks_passed"], report)

    def test_the_editor_role_still_cannot_publish(self):
        self.access = self.token(self.editor)
        batch = self.propose({"seo_title_en": EN})
        self.assertIn("Content publishers",
                      self.fails(self.access, "opal_content_prepare_publication", batch_id=batch))

    def test_restoring_brings_the_automatic_titles_back(self):
        before = self.titles()
        operation = self.publish(self.propose({"seo_title_en": EN, "seo_title_ar": AR}))
        summary = self.ok(self.access, "opal_content_prepare_restoration", operation_id=operation)
        self.ok(self.access, "opal_content_restore", operation_id=summary["operation_id"],
                confirmation_reference=summary["confirmation_reference"])
        self.assertEqual(self.titles(), before)

    def test_a_draft_saved_before_the_fields_existed_does_not_block_or_leak(self):
        for model, pk in ((ProductCategory, self.cat.pk), (ServicePage, self.service.pk)):
            obj = model.objects.get(pk=pk)
            obj.lead_en = "UNPUBLISHED draft"
            revision = obj.save_revision()
            for name in ("seo_title_en", "seo_title_ar"):
                revision.content.pop(name)
            revision.save(update_fields=["content"])
        self.publish(self.propose({"seo_title_en": EN}))
        for model, pk in ((ProductCategory, self.cat.pk), (ServicePage, self.service.pk)):
            obj = model.objects.get(pk=pk)
            self.assertEqual(obj.seo_title_en, EN)
            self.assertNotEqual(obj.lead_en, "UNPUBLISHED draft")
            draft = obj.get_latest_revision_as_object()
            self.assertEqual((draft.lead_en, draft.seo_title_en), ("UNPUBLISHED draft", EN))

    def test_messages_do_not_claim_an_english_fallback(self):
        Brand.objects.filter(slug="testbrand0").update(seo_title_en=EN, seo_title_ar=AR)
        answer = self.ok(self.access, "opal_content_validate", resource_id="brand:testbrand0",
                         values={"seo_title_ar": ""})
        self.assertIn("automatic title", str(answer["warnings"]))
        Brand.objects.filter(slug="testbrand0").update(seo_title_ar="")
        found = [f for f in audit.audit(self.restorer, scope="resource",
                                        resource_id="brand:testbrand0")["findings"]
                 if f["field"].startswith("seo_title")]
        self.assertEqual([(f["code"], f["field"], f["severity"]) for f in found],
                         [("seo_title_one_language", "seo_title_ar", "info")])
