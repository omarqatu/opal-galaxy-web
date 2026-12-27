"""25 end-to-end acceptance scenarios through the real /mcp JSON-RPC endpoint.

Every token here comes from the real local OAuth flow (consent page, authorization code with
PKCE, token endpoint) for an ordinary, non-superuser account with exactly its role. All data is
synthetic and test-only (``Testbrand``, ``ZX...``); nothing here is Opal Galaxy content.
"""
from __future__ import annotations

import base64
import datetime
import hashlib
import secrets
from urllib.parse import parse_qs, urlencode, urlparse

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from catalog.models import ProductCategory, Supply
from core.models import ContactNumbers, FaqItem, HomePage
from sitecontent.models import ContentChange, ContentOperation, TechnicalSource
from sitecontent.tests.base import BASE, ContentTestCase
from sitemcp.oauth import OAuthClient

ALL_BOXES = {"grant_content": "yes", "grant_content_publish": "yes",
             "grant_content_restore": "yes"}


class Scenarios(ContentTestCase):
    # ------------------------------------------------------------ real OAuth
    def connect(self, user, boxes=ALL_BOXES, scope="gallery:read", client_name="Claude"):
        redirect_uri = ("https://claude.ai/api/mcp/auth_callback" if client_name == "Claude"
                        else "https://chatgpt.com/connector_platform_oauth_redirect")
        client = OAuthClient.objects.filter(name=f"{client_name} (acceptance)").first()
        if client is None:
            client, _ = OAuthClient.register(name=f"{client_name} (acceptance)",
                                             redirect_uris=[redirect_uri], public=True)
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        query = urlencode({"response_type": "code", "client_id": client.client_id,
                           "redirect_uri": redirect_uri, "code_challenge": challenge,
                           "code_challenge_method": "S256", "state": "acc",
                           "resource": f"{BASE}/mcp", "scope": scope})
        self.client.force_login(user)
        response = self.client.post(reverse("sitemcp_oauth_authorize") + "?" + query,
                                    {"decision": "allow", **boxes})
        code = parse_qs(urlparse(response["Location"]).query)["code"][0]
        self.client.logout()
        token = self.client.post("/mcp/token/", {
            "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
            "client_id": client.client_id, "code_verifier": verifier,
            "resource": f"{BASE}/mcp"})
        self.assertEqual(token.status_code, 200, token.content)
        return token.json()["access_token"]

    def setUp(self):
        self.pub = self.connect(self.publisher)

    # ------------------------------------------------------------ helpers
    def sid(self, cat=0, brand=0):
        return f"supply:tst-cat{cat}/testbrand{brand}"

    def batch(self, access=None):
        return self.ok(access or self.pub, "opal_content_create_batch",
                       title="TEST acceptance")["batch_id"]

    def propose(self, batch, changes, access=None):
        result = self.ok(access or self.pub, "opal_content_propose_changes", batch_id=batch,
                         changes=changes)
        return [c["change_id"] for r in result["results"] for c in r.get("changes", [])], result

    def evidence(self, resource_id, change_ids, status="verified", access=None, **extra):
        return self.ok(access or self.pub, "opal_content_record_source",
                       resource_id=resource_id, title="TEST manufacturer catalogue 2026",
                       status=status, document_type="manufacturer_catalogue", pages="12",
                       change_ids=change_ids, **extra)["source"]["source_id"]

    def prepare(self, batch, access=None, **kwargs):
        return self.ok(access or self.pub, "opal_content_prepare_publication", batch_id=batch,
                       **kwargs)

    def publish(self, summary, access=None):
        return self.ok(access or self.pub, "opal_content_publish",
                       operation_id=summary["operation_id"],
                       confirmation_reference=summary["confirmation_reference"])

    def row(self, cat=0, brand=0):
        return Supply.objects.get(category__slug=f"tst-cat{cat}", brand__slug=f"testbrand{brand}")

    # ------------------------------------------------------------ scenarios
    def test_01_discover_capabilities_and_own_permissions(self):
        viewer = self.connect(self.viewer)
        caps = self.ok(viewer, "opal_content_capabilities")
        self.assertEqual(caps["your_permissions"], {"view": True, "propose": False,
                                                    "publish": False, "restore": False,
                                                    "expand_catalogue": False,
                                                    "publish_new_relationships": False})
        types = {r["resource_type"] for r in caps["resource_types"]}
        self.assertTrue({"supply", "faq", "working_hours", "working_day", "brand"} <= types)
        self.assertIn("evidence_rule", caps)

    def test_02_audit_finds_a_formatting_problem_and_writes_nothing(self):
        Supply.objects.filter(pk=self.row(0, 1).pk).update(models_text="ZX0100A·ZX0101A")
        before = list(Supply.objects.order_by("pk").values())
        result = self.ok(self.connect(self.viewer), "opal_content_audit", scope="all")
        self.assertIn((self.sid(0, 1), "invalid_separator"),
                      {(f["resource_id"], f["code"]) for f in result["findings"]})
        self.assertEqual(list(Supply.objects.order_by("pk").values()), before)

    def test_03_correct_one_catalogue_row_end_to_end(self):
        sibling_before = Supply.objects.filter(category__slug="tst-cat0").exclude(
            brand__slug="testbrand0").values()
        sibling_before = list(sibling_before.order_by("pk"))
        batch = self.batch()
        ids, _ = self.propose(batch, [{
            "resource_id": self.sid(), "rationale": "New 2026 range (TEST).",
            "model_groups": [{"heading": "Outdoor", "items": ["ZX0099A", "ZX0098A"]},
                             {"heading": "Indoor", "items": ["ZI0099"]}]}])
        self.evidence(self.sid(), ids)
        summary = self.prepare(batch)
        self.assertEqual(summary["included_count"], 1)
        self.assertEqual(summary["included"][0]["after"],
                         "Outdoor: ZX0099A · ZX0098A · Indoor: ZI0099")
        result = self.publish(summary)
        self.assertEqual(result["applied_count"], 1)
        self.assertEqual(self.row().models_text, "Outdoor: ZX0099A · ZX0098A · Indoor: ZI0099")
        self.assertEqual(list(Supply.objects.filter(category__slug="tst-cat0").exclude(
            brand__slug="testbrand0").values().order_by("pk")), sibling_before)
        audit = self.ok(self.pub, "opal_content_audit", operation_id=summary["operation_id"])
        self.assertTrue(audit["all_application_checks_passed"], audit)
        self.assertIn("NOT verified", audit["verification_scope"])
        for path in ("/products/tst-cat0/", "/ar/products/tst-cat0/"):
            page = self.client.get(path)
            self.assertContains(page, "ZX0099A", msg_prefix=path)
            self.assertContains(page, 'class="tech__data" dir="ltr" lang="en"', msg_prefix=path)

    def test_04_new_claim_without_evidence_is_excluded_until_a_source_is_linked(self):
        batch = self.batch()
        ids, _ = self.propose(batch, [{"resource_id": self.sid(),
                                       "specification_rows": ["12,000 BTU/h", "R32"]}])
        text = self.fails(self.pub, "opal_content_prepare_publication", batch_id=batch)
        self.assertIn("source", text)
        self.evidence(self.sid(), ids, status="requires_confirmation")
        self.assertIn("source", self.fails(self.pub, "opal_content_prepare_publication",
                                           batch_id=batch))
        self.evidence(self.sid(), ids, status="partially_verified")
        self.assertEqual(self.prepare(batch)["included_count"], 1)

    def test_05_layout_only_reformat_needs_no_evidence(self):
        Supply.objects.filter(pk=self.row().pk).update(
            models_text="Outdoor: ZX0000A ·  ZX0001A · Indoor: ZI0000")
        batch = self.batch()
        self.propose(batch, [{"resource_id": self.sid(), "values": {
            "models_text": "Outdoor: ZX0000A · ZX0001A · Indoor: ZI0000"}}])
        summary = self.prepare(batch)
        self.assertEqual(summary["excluded_count"], 0)
        self.publish(summary)

    def test_06_bulk_publication_with_a_brand_excluded_is_one_revision_per_category(self):
        batch = self.batch()
        changes = [{"resource_id": self.sid(c, b), "values": {"source": f"TEST p.{c}{b}"}}
                   for c in range(2) for b in range(3)]
        self.propose(batch, changes)
        revisions = {c.pk: c.revisions.count() for c in ProductCategory.objects.all()}
        summary = self.prepare(batch, exclude_brands=["testbrand2"])
        self.assertEqual(summary["included_count"], 4)
        self.assertEqual(summary["excluded_count"], 2)
        self.publish(summary)
        for cat in ProductCategory.objects.all():
            self.assertEqual(cat.revisions.count(), revisions[cat.pk] + 1)
        self.assertEqual(self.row(0, 2).source, "TEST catalogue p.1")
        self.assertEqual(ContentChange.objects.filter(status="proposed").count(), 2)

    def test_07_an_editors_unrelated_draft_survives_publication(self):
        cat = ProductCategory.objects.get(slug="tst-cat0")
        cat.lead_en = "Draft intro written in the admin (TEST)"
        cat.save_revision(user=self.other_publisher)
        batch = self.batch()
        self.propose(batch, [{"resource_id": self.sid(), "values": {"source": "TEST p.7"}}])
        summary = self.prepare(batch)
        self.assertTrue(summary["draft_preservation"])
        result = self.publish(summary)
        cat = ProductCategory.objects.get(slug="tst-cat0")
        self.assertTrue(cat.has_unpublished_changes)
        self.assertNotEqual(cat.lead_en, "Draft intro written in the admin (TEST)")
        draft = cat.latest_revision.as_object()
        self.assertEqual(draft.lead_en, "Draft intro written in the admin (TEST)")
        self.assertEqual([s.source for s in draft.supplies.all() if s.pk == self.row().pk],
                         ["TEST p.7"])
        self.assertTrue(result["applied"][0]["draft_preserved_as_revision"])

    def test_08_a_draft_that_changed_the_same_field_is_a_conflict(self):
        cat = ProductCategory.objects.get(slug="tst-cat0")
        draft = cat.serializable_data()
        for row in draft["supplies"]:
            if row["pk"] == self.row().pk:
                row["source"] = "Draft source (TEST)"
        cat.with_content_json(draft).save_revision(user=self.other_publisher)
        batch = self.batch()
        self.propose(batch, [{"resource_id": self.sid(), "values": {"source": "TEST p.8"}}])
        text = self.fails(self.pub, "opal_content_prepare_publication", batch_id=batch)
        self.assertIn("draft", text.lower())
        self.assertEqual(self.row().source, "TEST catalogue p.1")

    def test_09_a_live_edit_after_preparation_stops_execution(self):
        batch = self.batch()
        self.propose(batch, [{"resource_id": "brand:testbrand1", "values": {"line_en": "New"}}])
        summary = self.prepare(batch)
        from catalog.models import Brand
        Brand.objects.filter(slug="testbrand1").update(line_en="Changed in the admin")
        text = self.fails(self.pub, "opal_content_publish",
                          operation_id=summary["operation_id"],
                          confirmation_reference=summary["confirmation_reference"])
        self.assertIn("Nothing was changed", text)
        self.assertEqual(Brand.objects.get(slug="testbrand1").line_en, "Changed in the admin")

    def test_10_repeating_publish_does_not_publish_twice(self):
        batch = self.batch()
        self.propose(batch, [{"resource_id": "brand:testbrand0", "values": {"line_en": "A"}}])
        summary = self.prepare(batch)
        first = self.publish(summary)
        second = self.publish(summary)
        self.assertFalse(first["idempotent_replay"])
        self.assertTrue(second["idempotent_replay"])
        self.assertEqual(ContentOperation.objects.get().items.count(), 1)

    def test_11_an_expired_preparation_is_refused(self):
        batch = self.batch()
        self.propose(batch, [{"resource_id": "brand:testbrand0", "values": {"line_en": "B"}}])
        summary = self.prepare(batch)
        ContentOperation.objects.filter(uuid=summary["operation_id"]).update(
            expires=timezone.now() - datetime.timedelta(seconds=1))
        self.assertIn("expired", self.fails(
            self.pub, "opal_content_publish", operation_id=summary["operation_id"],
            confirmation_reference=summary["confirmation_reference"]))

    def test_12_a_wrong_confirmation_reference_is_refused(self):
        batch = self.batch()
        self.propose(batch, [{"resource_id": "brand:testbrand0", "values": {"line_en": "C"}}])
        summary = self.prepare(batch)
        self.assertIn("does not match", self.fails(
            self.pub, "opal_content_publish", operation_id=summary["operation_id"],
            confirmation_reference="000000000000"))
        from catalog.models import Brand
        self.assertNotEqual(Brand.objects.get(slug="testbrand0").line_en, "C")

    def test_13_another_person_or_client_cannot_execute_it(self):
        batch = self.batch()
        self.propose(batch, [{"resource_id": "brand:testbrand0", "values": {"line_en": "D"}}])
        summary = self.prepare(batch)
        other_person = self.connect(self.other_publisher)
        self.fails(other_person, "opal_content_publish", operation_id=summary["operation_id"],
                   confirmation_reference=summary["confirmation_reference"])
        other_client = self.connect(self.publisher, client_name="ChatGPT")
        self.fails(other_client, "opal_content_publish", operation_id=summary["operation_id"],
                   confirmation_reference=summary["confirmation_reference"])
        self.assertEqual(ContentOperation.objects.get().state, ContentOperation.PREPARED)

    def test_14_ai_editor_proposes_and_a_person_publishes(self):
        ai = self.connect(self.editor)
        self.assertNotIn("content:publish", self.rpc("tools/list", access=ai).content.decode())
        batch = self.batch(ai)
        ids, _ = self.propose(batch, [{"resource_id": self.sid(1, 1),
                                       "specification_rows": ["18,000 BTU/h", "R32"]}], ai)
        self.evidence(self.sid(1, 1), ids, access=ai)
        response = self.call(ai, "opal_content_prepare_publication", batch_id=batch)
        self.assertEqual(response.status_code, 403)  # no content:publish on the AI's grant
        result = self.publish(self.prepare(batch))
        self.assertEqual(result["applied_count"], 1)
        self.assertEqual(self.row(1, 1).specs, "18,000 BTU/h\nR32")

    def test_15_add_a_faq_that_is_not_featured(self):
        batch = self.batch()
        added = self.ok(self.pub, "opal_content_add_faq", batch_id=batch,
                        question_en="Do you service TEST units?",
                        question_ar="هل تقدمون الصيانة لوحدات الاختبار؟",
                        answer_en="Yes (TEST).", answer_ar="نعم (اختبار).")
        self.assertFalse(added["change"]["proposed_value"]["featured"])
        self.publish(self.prepare(batch))
        faq = FaqItem.objects.get(question_en="Do you service TEST units?")
        self.assertFalse(faq.featured)
        self.assertEqual(faq.sort_order, 3)
        self.assertEqual(FaqItem.objects.count(), 4)

    def test_16_feature_and_reorder_the_faq(self):
        batch = self.batch()
        ids = [f"faq:{f.pk}" for f in reversed(self.faqs)]
        self.ok(self.pub, "opal_content_reorder_faq", batch_id=batch, faq_ids=ids)
        self.propose(batch, [{"resource_id": f"faq:{self.faqs[2].pk}",
                              "values": {"featured": True}}])
        self.publish(self.prepare(batch))
        order = list(HomePage.objects.get(pk=self.home.pk).faqs.order_by(
            "sort_order").values_list("pk", flat=True))
        self.assertEqual(order, [f.pk for f in reversed(self.faqs)])
        self.assertTrue(FaqItem.objects.get(pk=self.faqs[2].pk).featured)

    def test_17_working_hours_and_a_bilingual_holiday_note(self):
        batch = self.batch()
        _ids, result = self.propose(batch, [
            {"resource_id": "working_hours", "values": {
                "working_hours_note_en": "Closed on 1 January 2027 (TEST).",
                "working_hours_note_ar": "مغلق يوم 1 يناير 2027 (اختبار)."}},
            {"resource_id": "working_day:thursday", "values": {"closes_at": "14:00"}}])
        warnings = str(result)
        self.assertIn("no automatic expiry", warnings.lower())
        self.publish(self.prepare(batch))
        contact = ContactNumbers.objects.get(pk=self.contact.pk)
        self.assertEqual(contact.working_hours_note_en, "Closed on 1 January 2027 (TEST).")
        self.assertEqual(contact.working_hours.get(weekday=5).closes_at, datetime.time(14))
        self.assertEqual(contact.call_number, "971500000000")

    def test_18_contact_details_cannot_be_changed(self):
        batch = self.batch()
        result = self.ok(self.pub, "opal_content_propose_changes", batch_id=batch, changes=[
            {"resource_id": "working_hours", "values": {"call_number": "971599999999"}}])
        self.assertEqual(result["rejected"], 1)
        self.assertEqual(ContactNumbers.objects.get(pk=self.contact.pk).call_number,
                         "971500000000")

    def test_19_the_privacy_policy_is_out_of_reach(self):
        self.fails(self.pub, "opal_content_get", resource_id=f"page:{self.privacy.pk}")
        result = self.ok(self.pub, "opal_content_propose_changes", batch_id=self.batch(),
                         changes=[{"resource_id": f"page:{self.privacy.pk}",
                                   "values": {"title_en": "Changed"}}])
        self.assertEqual(result["rejected"], 1)

    def test_20_restore_a_publication(self):
        restorer = self.connect(self.restorer)
        batch = self.batch(restorer)
        self.propose(batch, [{"resource_id": "brand:testbrand0", "values": {"line_en": "E"}},
                             {"resource_id": self.sid(), "values": {"source": "TEST p.20"}}],
                     restorer)
        published = self.publish(self.prepare(batch, restorer), restorer)
        prepared = self.ok(restorer, "opal_content_prepare_restoration",
                           operation_id=published["operation_id"])
        self.assertEqual(prepared["included_count"], 2)
        restored = self.ok(restorer, "opal_content_restore",
                           operation_id=prepared["operation_id"],
                           confirmation_reference=prepared["confirmation_reference"])
        self.assertEqual(restored["restores"], published["reference"])
        from catalog.models import Brand
        self.assertEqual(Brand.objects.get(slug="testbrand0").line_en, "Line 0")
        self.assertEqual(self.row().source, "TEST catalogue p.1")
        self.assertEqual(ContentOperation.objects.filter(operation="restore",
                                                         state="executed").count(), 1)

    def test_21_selective_restoration_skips_a_field_edited_since(self):
        restorer = self.connect(self.restorer)
        batch = self.batch(restorer)
        self.propose(batch, [{"resource_id": "brand:testbrand0",
                              "values": {"line_en": "F", "line_ar": "ف"}}], restorer)
        published = self.publish(self.prepare(batch, restorer), restorer)
        from catalog.models import Brand
        Brand.objects.filter(slug="testbrand0").update(line_ar="عدل لاحقا")
        prepared = self.ok(restorer, "opal_content_prepare_restoration",
                           operation_id=published["operation_id"])
        self.assertEqual(prepared["included_count"], 1)
        self.assertEqual(prepared["excluded"][0]["field"], "line_ar")
        self.ok(restorer, "opal_content_restore", operation_id=prepared["operation_id"],
                confirmation_reference=prepared["confirmation_reference"])
        brand = Brand.objects.get(slug="testbrand0")
        self.assertEqual((brand.line_en, brand.line_ar), ("Line 0", "عدل لاحقا"))

    def test_22_superseding_a_source_keeps_its_history(self):
        old = self.evidence(self.sid(), [])
        new = self.evidence(self.sid(), [], supersedes=old)
        listed = self.ok(self.pub, "opal_content_get_sources", resource_id=self.sid())
        by_id = {s["source_id"]: s for s in listed["sources"]}
        self.assertEqual(by_id[old]["status"], "superseded")
        self.assertEqual(by_id[new]["status"], "verified")
        self.assertEqual(TechnicalSource.objects.count(), 2)
        self.assertIn("client", str(listed).lower())

    def test_23_an_old_gallery_connection_gains_nothing_until_new_consent(self):
        old = self.connect(self.publisher, boxes={})
        names = {t["name"] for t in self.rpc("tools/list", access=old).json()["result"]["tools"]}
        self.assertFalse(any(n.startswith("opal_content_") for n in names))
        self.assertEqual(self.call(old, "opal_content_capabilities").status_code, 403)
        renewed = self.connect(self.publisher, boxes={"grant_content": "yes"})
        self.ok(renewed, "opal_content_capabilities")
        self.assertEqual(self.call(renewed, "opal_content_prepare_publication",
                                   batch_id="x").status_code, 403)

    @override_settings(OPAL_MCP_CONTENT_ENABLED=False)
    def test_24_switching_the_flag_off_hides_and_refuses_everything(self):
        names = {t["name"] for t in self.rpc("tools/list", access=self.pub).json()[
            "result"]["tools"]}
        self.assertFalse(any(n.startswith("opal_content_") for n in names))
        self.assertIn("switched off", self.fails(self.pub, "opal_content_capabilities"))

    def test_25_history_and_before_after_comparison(self):
        batch = self.batch()
        self.propose(batch, [{"resource_id": "brand:testbrand2", "values": {"line_en": "G"}}])
        summary = self.prepare(batch)
        self.publish(summary)
        compared = self.ok(self.pub, "opal_content_audit", operation_id=summary["operation_id"],
                           compare_only=True)
        self.assertIn("G", str(compared))
        history = self.ok(self.pub, "opal_content_get_history", resource_id="brand:testbrand2")
        self.assertEqual(history["total"], 1)
        detail = self.ok(self.pub, "opal_content_get_history",
                         operation_id=summary["operation_id"])
        self.assertEqual(detail["operation"]["approval_mechanism"],
                         "mcp_client_mediated_confirmation")
