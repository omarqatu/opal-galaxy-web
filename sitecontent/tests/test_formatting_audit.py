"""Catalogue formatting contract (production renderer) and read-only audits."""
from __future__ import annotations

from django.db import connection
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext

from catalog.models import ProductCategory, Supply
from core.models import ContactNumbers, FaqItem
from sitecontent import audit, formatting, validation
from sitecontent.models import ContentBatch, ContentChange, ContentOperation, TechnicalSource
from sitecontent.permissions import ContentError
from sitecontent.tests.base import ContentTestCase


class FormattingContractTests(SimpleTestCase):
    def test_structured_groups_compile_to_the_stored_format_and_round_trip(self):
        groups = [{"heading": "Outdoor", "items": ["ZX100A", "ZX101A"]},
                  {"heading": "Indoor", "items": ["ZI100"]}]
        text, errors = formatting.compile_model_groups(groups)
        self.assertEqual(errors, [])
        self.assertEqual(text, "Outdoor: ZX100A · ZX101A · Indoor: ZI100")
        result = formatting.analyse_models_text(text, intended=groups)
        self.assertTrue(result["round_trip_ok"])
        self.assertEqual(result["group_headings"], ["Outdoor", "Indoor"])
        self.assertEqual(result["rendered_items"], ["ZX100A", "ZX101A", "ZI100"])

    def test_first_group_may_be_unlabelled_later_groups_may_not(self):
        _text, errors = formatting.compile_model_groups(
            [{"items": ["ZX1"]}, {"items": ["ZX2"]}])
        self.assertIn("missing_heading", [e["code"] for e in errors])
        _text, errors = formatting.compile_model_groups([{"items": ["ZX1"]},
                                                         {"heading": "Indoor", "items": ["Z2"]}])
        self.assertEqual(errors, [])

    def test_invalid_headings_and_items_are_refused(self):
        for groups, code in (
                ([{"heading": "outdoor", "items": ["ZX1"]}], "invalid_heading"),
                ([{"heading": "Outdoor", "items": ["ZX1 · ZX2"]}], "separator_inside_item"),
                ([{"heading": "Outdoor", "items": [" "]}], "empty_item"),
                ([{"heading": "Outdoor", "items": []}], "group_items_invalid"),
                ([], "model_groups_empty")):
            _text, errors = formatting.compile_model_groups(groups)
            self.assertIn(code, [e["code"] for e in errors], groups)

    def test_separator_must_be_spaced_middle_dot(self):
        codes = [i["code"] for i in formatting.analyse_models_text("ZX1·ZX2")["issues"]]
        self.assertIn("invalid_separator", codes)
        codes = [i["code"] for i in formatting.analyse_models_text("ZX1 • ZX2")["issues"]]
        self.assertIn("bullet_character", codes)
        codes = [i["code"] for i in formatting.analyse_models_text("**ZX1**")["issues"]]
        self.assertIn("markdown_not_allowed", codes)
        codes = [i["code"] for i in formatting.analyse_models_text("<b>ZX1</b>")["issues"]]
        self.assertIn("html_not_allowed", codes)
        codes = [i["code"] for i in formatting.analyse_models_text("ZX1\nZX2")["issues"]]
        self.assertIn("models_multiline", codes)

    def test_numeric_continuation_is_reported_not_rewritten(self):
        text = "50ZPM 36 · 48 · 60"
        result = formatting.analyse_models_text(
            text, intended=[{"heading": "", "items": ["50ZPM 36", "48", "60"]}])
        self.assertEqual(result["canonical_text"], text)
        codes = [i["code"] for i in result["issues"]]
        self.assertIn("numeric_continuation", codes)
        self.assertIn("round_trip_mismatch", codes)
        self.assertFalse(result["round_trip_ok"])

    def test_refrigerants_are_not_highlighted_as_models(self):
        result = formatting.analyse_models_text("ZX100A · R32 · R410A · R22")
        self.assertNotIn("R32", result["highlighted_identifiers"])
        self.assertNotIn("R410A", result["highlighted_identifiers"])
        self.assertEqual(set(result["refrigerants_not_highlighted"]), {"R32", "R410A", "R22"})

    def test_unrecognised_heading_is_warned(self):
        codes = [i["code"] for i in formatting.analyse_models_text(
            "outdoor units: ZX1")["issues"]]
        self.assertIn("unrecognised_heading", codes)

    def test_spec_rows(self):
        text, errors = formatting.compile_spec_rows(["9,000 – 24,000 BTU/h", "R32 · Inverter"])
        self.assertEqual(errors, [])
        result = formatting.analyse_specs(text)
        self.assertEqual(result["capacity_highlighted_rows"], [0])
        self.assertTrue(result["displayed"])
        _t, errors = formatting.compile_spec_rows(["ok", "  "])
        self.assertIn("empty_row", [e["code"] for e in errors])
        codes = [i["code"] for i in formatting.analyse_specs("R32\n\nInverter")["issues"]]
        self.assertIn("empty_spec_row", codes)
        codes = [i["code"] for i in formatting.analyse_specs("R32\n9,000 BTU/h")["issues"]]
        self.assertIn("capacity_not_first", codes)
        codes = [i["code"] for i in formatting.analyse_specs("- R32")["issues"]]
        self.assertIn("markdown_not_allowed", codes)

    def test_pending_hides_specifications(self):
        result = formatting.analyse_specs("R32", pending=True)
        self.assertFalse(result["displayed"])
        self.assertIn("confirmed on the quote", result["display_note"])

    def test_tonnage(self):
        self.assertEqual(formatting.check_tonnage("1.5", "3"), [])
        self.assertEqual(formatting.check_tonnage(None, None), [])
        codes = [i["code"] for i in formatting.check_tonnage("5", "3")]
        self.assertIn("tonnage_range_inverted", codes)
        codes = [i["code"] for i in formatting.check_tonnage("1.555", None)]
        self.assertIn("tonnage_precision", codes)
        codes = [i["code"] for i in formatting.check_tonnage("-1", None)]
        self.assertIn("tonnage_not_positive", codes)
        codes = [i["code"] for i in formatting.check_tonnage("abc", None)]
        self.assertIn("tonnage_not_a_number", codes)

    def test_material_tokens_ignore_layout(self):
        self.assertEqual(formatting.material_tokens("Outdoor: ZX1 · ZX2"),
                         formatting.material_tokens("Outdoor:  ZX1  ·  ZX2"))
        self.assertNotEqual(formatting.material_tokens("ZX1 · ZX2"),
                            formatting.material_tokens("ZX1 · ZX3"))


class ValidateToolTests(ContentTestCase):
    def test_validate_renders_english_and_arabic_left_to_right(self):
        result = self.ok(self.token(self.viewer), "opal_content_validate",
                         resource_id=f"supply:{self.cat.slug}/{self.supply.brand.slug}",
                         model_groups=[{"heading": "Outdoor", "items": ["ZX900A"]},
                                       {"heading": "Indoor", "items": ["ZI900"]}],
                         specification_rows=["12,000 BTU/h", "R32"])
        self.assertTrue(result["formatting_valid"])
        self.assertFalse(result["saved"])
        self.assertIn("not assessed", result["evidence"])
        rendering = result["expected_public_rendering"]
        for lang in ("en", "ar"):
            self.assertTrue(rendering[lang]["models_block_ltr_english"], lang)
            self.assertTrue(rendering[lang]["specs_block_ltr_english"], lang)
            self.assertEqual(rendering[lang]["items_missing_from_html"], [])
            self.assertEqual(rendering[lang]["capacity_highlighted_rows"], 1)
        self.assertEqual(Supply.objects.get(pk=self.supply.pk).models_text,
                         self.supply.models_text)

    def test_validate_without_resource_checks_the_contract_alone(self):
        result = self.ok(self.token(self.viewer), "opal_content_validate",
                         model_groups=[{"heading": "bad heading", "items": ["ZX1"]}])
        self.assertFalse(result["formatting_valid"])

    def test_validate_reports_structure_errors(self):
        result = self.ok(self.token(self.viewer), "opal_content_validate",
                         resource_id="working_day:friday", values={"opens_at": "25:99"})
        self.assertFalse(result["structure_valid"])

    def test_validate_changes_nothing(self):
        with CaptureQueriesContext(connection) as queries:
            validation.validate(self.viewer, resource_id=f"supply:{self.cat.slug}/testbrand0",
                                values={"specs": "R32"})
        writes = [q["sql"] for q in queries.captured_queries
                  if q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))]
        self.assertEqual(writes, [])


class AuditTests(ContentTestCase):
    def snapshot(self):
        return (list(Supply.objects.order_by("pk").values()),
                list(FaqItem.objects.order_by("pk").values()),
                list(ProductCategory.objects.order_by("pk").values()),
                ContentBatch.objects.count(), ContentChange.objects.count(),
                ContentOperation.objects.count(), TechnicalSource.objects.count())

    def test_audit_all_is_read_only(self):
        before = self.snapshot()
        with CaptureQueriesContext(connection) as queries:
            result = audit.audit(self.viewer, scope="all")
        writes = [q["sql"] for q in queries.captured_queries
                  if q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))]
        self.assertEqual(writes, [])
        self.assertEqual(self.snapshot(), before)
        self.assertIn("findings", result)
        self.assertIn("completeness", result)

    def test_audit_finds_planted_problems(self):
        Supply.objects.filter(pk=self.supply.pk).update(models_text="ZX1·ZX2", specs="",
                                                        source="")
        Supply.objects.filter(pk=self.sibling.pk).update(pending=True)
        result = audit.audit(self.viewer, scope="category", category=self.cat.slug)
        codes = {(f["resource_id"], f["code"]) for f in result["findings"]}
        sid = f"supply:{self.cat.slug}/testbrand0"
        self.assertIn((sid, "invalid_separator"), codes)
        self.assertIn((sid, "specs_missing"), codes)
        self.assertIn((sid, "source_missing"), codes)
        self.assertIn((f"supply:{self.cat.slug}/testbrand1", "awaiting_confirmation"), codes)
        for finding in result["findings"]:
            for key in ("severity", "resource_id", "field", "code", "category", "explanation",
                        "suggested_action", "human_review_required"):
                self.assertIn(key, finding)

    def test_audit_never_claims_accuracy(self):
        result = audit.audit(self.viewer, scope="all")
        text = str(result).lower()
        self.assertNotIn("technically correct", text.replace("never claims technically correct",
                                                             ""))
        completeness = result["completeness"]
        self.assertIn("definition", completeness)
        self.assertEqual(completeness["catalogue_entries"], 6)
        self.assertEqual(completeness["entries_showing_specifications"], 6)

    def test_conflicting_source_is_reported(self):
        TechnicalSource.objects.create(
            reference="SRC-TEST-0001", supply=self.supply, category_slug=self.cat.slug,
            brand_slug="testbrand0", title="TEST", status=TechnicalSource.CONFLICTING)
        result = audit.audit(self.viewer, scope="resource",
                             resource_id=f"supply:{self.cat.slug}/testbrand0")
        self.assertIn("conflicting_evidence", {f["code"] for f in result["findings"]})

    def test_missing_arabic_is_reported(self):
        FaqItem.objects.filter(pk=self.faqs[1].pk).update(answer_ar="")
        result = audit.audit(self.viewer, scope="resource", resource_id=f"faq:{self.faqs[1].pk}")
        self.assertIn("translation_missing", {f["code"] for f in result["findings"]})

    def test_holiday_note_without_expiry_is_flagged(self):
        contact = ContactNumbers.objects.get(pk=self.contact.pk)
        contact.working_hours_note_en = "Closed for Eid"
        contact.save()
        result = audit.audit(self.viewer, scope="resource", resource_id="working_hours")
        self.assertTrue(any("note" in f["field"] for f in result["findings"]), result)

    def test_audit_needs_view_permission(self):
        with self.assertRaises(ContentError):
            audit.audit(self.nobody, scope="all")

    def test_audit_tool_through_mcp(self):
        result = self.ok(self.token(self.viewer), "opal_content_audit", scope="brand",
                         brand="testbrand0")
        self.assertTrue(all(f["resource_id"].endswith("/testbrand0") or
                            not f["resource_id"].startswith("supply:")
                            for f in result["findings"]))
