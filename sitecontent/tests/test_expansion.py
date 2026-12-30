"""Catalogue expansion: discovery, proposals, evidence, formatting, publication, Wagtail integrity,
security, restoration and backward compatibility. FICTIONAL TEST DATA throughout."""
from __future__ import annotations

import json
from io import StringIO
from unittest import mock

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import override_settings
from django.utils import timezone

from catalog.models import Brand, KnowItem, ProductCategory, Supply
from sitecontent import audit, engine, expansion, operations, proposals, sources
from sitecontent.models import ContentChange, ContentOperation, TechnicalSource
from sitecontent.permissions import (ContentDisabled, ContentError, ContentNotFound,
                                     ContentPermissionRefused)
from sitecontent.tests.base import perm
from sitecontent.tests.expansion_base import ALL_WITH_EXPAND, ExpansionTestCase, entry


def live_supply(cat, brand):
    return Supply.objects.filter(category__slug=cat, brand__slug=brand).first()


# ================================================================ A. discovery
class DiscoveryTests(ExpansionTestCase):
    def test_missing_relationships_of_a_brand(self):
        out = expansion.catalogue_matrix(self.expander, brand="zbrand0", relationship="missing")
        self.assertEqual((out["existing_count"], out["missing_count"]), (0, 2))
        self.assertEqual([c["category"] for c in out["cells"]], ["tst-cat0", "tst-cat1"])
        for cell in out["cells"]:
            self.assertEqual(cell["relationship"], "not_associated")
            self.assertEqual(cell["commercial_availability"], "not_verified")
            self.assertTrue(cell["requires_commercial_confirmation"])
            self.assertFalse(cell["publicly_visible"])
            self.assertIsNone(cell["resource_id"])
            self.assertEqual(cell["proposed_resource_id"], f"supply:{cell['category']}/zbrand0")
            self.assertTrue(cell["can_propose"])
        self.assertIn("not evidence", out["commercial_note"])

    def test_existing_relationships_of_a_brand(self):
        out = expansion.catalogue_matrix(self.viewer, brand="testbrand0", relationship="existing")
        self.assertEqual((out["existing_count"], out["missing_count"]), (2, 0))
        cell = out["cells"][0]
        self.assertEqual(cell["relationship"], "existing")
        self.assertEqual(cell["resource_id"], "supply:tst-cat0/testbrand0")
        self.assertTrue(cell["publicly_visible"])
        self.assertIn("/brands/testbrand0/", cell["public_locations"])
        self.assertFalse(cell["can_propose"])
        self.assertFalse(out["expansion"]["you_may_propose"])  # a viewer

    def test_category_centric_discovery(self):
        out = expansion.catalogue_matrix(self.viewer, category="tst-cat0")
        self.assertEqual((out["existing_count"], out["missing_count"]), (3, 5))
        self.assertEqual(out["total"], 8)
        self.assertEqual(out["category"]["resource_id"], "category:tst-cat0")
        self.assertEqual({c["brand"] for c in out["cells"] if c["relationship"] == "existing"},
                         {"testbrand0", "testbrand1", "testbrand2"})

    def test_invalid_brand_and_category(self):
        with self.assertRaises(ContentNotFound):
            expansion.catalogue_matrix(self.viewer, brand="no-such-brand")
        with self.assertRaises(ContentNotFound):
            expansion.catalogue_matrix(self.viewer, category="no-such-category")
        with self.assertRaises(ContentError):
            expansion.catalogue_matrix(self.viewer, relationship="everything")

    def test_unpublished_category_is_never_listed(self):
        hidden = ProductCategory.objects.create(slug="tst-hidden", name_en="TST hidden", live=False)
        out = expansion.catalogue_matrix(self.viewer, relationship="all", page_size=100)
        self.assertNotIn("tst-hidden", {c["category"] for c in out["cells"]})
        with self.assertRaises(ContentNotFound):
            expansion.catalogue_matrix(self.viewer, category=hidden.slug)
        result = self.add(self.batch(), entry("tst-hidden", "zbrand0"))["results"][0]
        self.assertEqual(result["status"], "rejected")
        self.assertIn("No published product category", result["error"])

    def test_pagination_is_complete_and_stable(self):
        seen = []
        page = 1
        while True:
            out = expansion.catalogue_matrix(self.viewer, page=page, page_size=3)
            seen += [(c["category"], c["brand"]) for c in out["cells"]]
            if not out["has_more"]:
                break
            page += 1
        self.assertEqual(len(seen), 16)  # 2 live categories x 8 brands
        self.assertEqual(len(set(seen)), 16)

    def test_other_editors_proposals_stay_private(self):
        batch = self.batch(self.expander)
        self.add(batch, entry("tst-cat0", "zbrand0"), user=self.expander)
        mine = expansion.catalogue_matrix(self.expander, brand="zbrand0", category="tst-cat0")
        self.assertEqual(mine["cells"][0]["proposal_status"], "proposed")
        self.assertEqual(mine["proposed_count"], 1)
        other = expansion.catalogue_matrix(self.expander2, brand="zbrand0", category="tst-cat0")
        self.assertIsNone(other["cells"][0]["proposal_status"])
        self.assertEqual(other["cells"][0]["proposals"], [])
        self.assertEqual(other["proposed_count"], 0)
        proposed = expansion.catalogue_matrix(self.expander2, relationship="proposed")
        self.assertEqual(proposed["cells"], [])
        # A publisher reviews everyone's work.
        pub = expansion.catalogue_matrix(self.xpublisher, relationship="proposed")
        self.assertEqual([(c["category"], c["brand"]) for c in pub["cells"]],
                         [("tst-cat0", "zbrand0")])

    def test_matrix_needs_view_permission(self):
        with self.assertRaises(ContentPermissionRefused):
            expansion.catalogue_matrix(self.nobody)


# ================================================================ B. creation proposals
class ProposalTests(ExpansionTestCase):
    def test_single_proposal_creates_nothing_live(self):
        cat = ProductCategory.objects.get(slug="tst-cat0")
        revisions = cat.revisions.count()
        batch = self.batch(self.expander)
        result = self.add(batch, entry("tst-cat0", "zbrand0"), user=self.expander)
        row = result["results"][0]
        self.assertEqual(row["status"], "proposed")
        self.assertIsNone(row["identity"]["supply_id"])
        self.assertEqual(row["identity"]["proposal_id"], row["change_id"])
        self.assertEqual(row["identity"]["target_key"],
                         expansion.target_key(cat.pk, self.zbrands[0].pk))
        self.assertTrue(row["new_commercial_relationship"])
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))
        cat.refresh_from_db()
        self.assertEqual(cat.revisions.count(), revisions)
        self.assertFalse(cat.has_unpublished_changes)
        page = self.client.get("/products/tst-cat0/")
        self.assertNotContains(page, "ZQ-A100")
        self.assertNotContains(self.client.get("/brands/zbrand0/"), "ZQ-A100")
        change = ContentChange.objects.get(uuid=row["change_id"])
        self.assertEqual((change.kind, change.object_pk, change.field),
                         ("create", None, "__create__"))
        self.assertEqual(change.proposed_value["brand"], self.zbrands[0].pk)

    def test_several_brands_in_one_category_and_categories_for_one_brand(self):
        batch = self.batch()
        result = self.add(batch, entry("tst-cat0", "zbrand0", "A"),
                          entry("tst-cat0", "zbrand1", "B"), entry("tst-cat1", "zbrand0", "C"))
        self.assertEqual(result["counts"], {"proposed": 3})
        self.assertEqual(Supply.objects.filter(brand__slug__startswith="zbrand").count(), 0)

    def test_existing_relationship_is_reported_not_duplicated(self):
        batch = self.batch()
        row = self.add(batch, entry("tst-cat0", "testbrand0"))["results"][0]
        self.assertEqual(row["status"], "already_exists")
        self.assertEqual(row["resource_id"], "supply:tst-cat0/testbrand0")
        self.assertIn("opal_content_propose_changes", row["explanation"])
        self.assertFalse(ContentChange.objects.filter(kind="create").exists())

    def test_replacement_and_unchanged(self):
        batch = self.batch()
        first = self.add(batch, entry("tst-cat0", "zbrand0", "A"))["results"][0]
        same = self.add(batch, entry("tst-cat0", "zbrand0", "A"))["results"][0]
        self.assertEqual(same["status"], "unchanged")
        self.assertEqual(same["change_id"], first["change_id"])
        second = self.add(batch, entry("tst-cat0", "zbrand0", "B"))["results"][0]
        self.assertEqual(second["status"], "replaced")
        self.assertEqual(second["replaced"][0]["change_id"], first["change_id"])
        self.assertEqual(ContentChange.objects.get(uuid=first["change_id"]).status, "superseded")
        active = ContentChange.objects.filter(kind="create", status="proposed")
        self.assertEqual(active.count(), 1)
        self.assertIn("ZQ-B100", active.get().proposed_value["models_text"])

    def test_replacement_does_not_carry_evidence_silently(self):
        batch = self.batch()
        src = self.source("tst-cat0", "zbrand0")
        self.add(batch, entry("tst-cat0", "zbrand0", "A", source_ids=[src]))
        second = self.add(batch, entry("tst-cat0", "zbrand0", "B"))["results"][0]
        self.assertEqual(second["source_references"], [])
        self.assertTrue(any(src in w for w in second["warnings"]))

    def test_database_allows_one_active_creation_per_cell_per_batch(self):
        batch = self.batch()
        change_id = self.add(batch, entry("tst-cat0", "zbrand0"))["results"][0]["change_id"]
        existing = ContentChange.objects.get(uuid=change_id)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ContentChange.objects.create(
                batch=existing.batch, kind="create", resource_type="supply",
                resource_id=existing.resource_id, boundary=existing.boundary,
                target_key=existing.target_key, field="__create__",
                proposed_value=existing.proposed_value)

    def test_withdrawal(self):
        batch = self.batch()
        change_id = self.propose_creation(batch, "tst-cat0", "zbrand0")
        proposals.review_batch(self.xpublisher, batch_id=batch, withdraw_change_ids=[change_id])
        self.assertEqual(ContentChange.objects.get(uuid=change_id).status, "withdrawn")
        with self.assertRaises(ContentError):
            self.prepare(batch)

    def test_one_invalid_entry_does_not_affect_another(self):
        batch = self.batch()
        result = self.add(batch, entry("tst-cat0", "zbrand0"),
                          {"category": "tst-cat0", "brand": "zbrand1", "models_text": "   "},
                          entry("tst-cat0", "no-such-brand"),
                          {**entry("tst-cat1", "zbrand1"), "slug": "x"})
        statuses = [r["status"] for r in result["results"]]
        self.assertEqual(statuses, ["proposed", "rejected", "rejected", "rejected"])
        self.assertIn("models_text", result["results"][1]["error"])
        self.assertIn("No brand", result["results"][2]["error"])
        self.assertIn("cannot be set", result["results"][3]["error"])

    def test_validate_only_previews_and_saves_nothing(self):
        result = expansion.add_supply(self.expander, batch_id="", validate_only=True,
                                      entries=[entry("tst-cat0", "zbrand0")])
        row = result["results"][0]
        self.assertEqual(row["status"], "valid")
        self.assertFalse(ContentChange.objects.exists())
        rendering = row["preview"]["expected_public_rendering"]
        self.assertTrue(rendering["ar"]["models_block_ltr_english"])
        self.assertTrue(rendering["ar"]["specs_block_ltr_english"])
        self.assertEqual(rendering["en"]["items_missing_from_html"], [])
        self.assertEqual(rendering["en"]["capacity_highlighted_rows"], 1)
        self.assertIn("/brands/zbrand0/", row["public_locations_after_publication"])

    def test_brand_and_global_order_untouched_by_proposals(self):
        before = list(Brand.objects.values_list("slug", "sort_order", "name"))
        self.propose_creation(self.batch(), "tst-cat0", "zbrand0")
        self.assertEqual(list(Brand.objects.values_list("slug", "sort_order", "name")), before)


# ================================================================ C. evidence
class EvidenceTests(ExpansionTestCase):
    def test_evidence_before_the_entry_exists(self):
        ref = self.source("tst-cat0", "zbrand0", user=self.expander)
        src = TechnicalSource.objects.get(reference=ref)
        self.assertIsNone(src.supply_id)
        self.assertEqual((src.category.slug, src.brand.slug), ("tst-cat0", "zbrand0"))
        listed = sources.list_sources(self.expander, resource_id="supply:tst-cat0/zbrand0")
        self.assertEqual([s["source_id"] for s in listed["sources"]], [ref])
        self.assertTrue(listed["sources"][0]["for_proposed_relationship"])
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))

    def test_recording_for_an_unknown_cell_is_not_found(self):
        with self.assertRaises(ContentNotFound):
            self.source("tst-cat0", "no-such-brand")
        with self.assertRaises(ContentNotFound):
            self.source("no-such-cat", "zbrand0")

    def test_missing_evidence_excludes_the_creation(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0", evidence=False)
        with self.assertRaises(ContentError) as caught:
            self.prepare(batch)
        self.assertIn("models_text", str(caught.exception))

    def test_field_specific_evidence(self):
        batch = self.batch()
        models_src = self.source("tst-cat0", "zbrand0", field="models_text")
        change_id = self.add(batch, entry("tst-cat0", "zbrand0", source_ids=[models_src])
                             )["results"][0]["change_id"]
        self.propose_creation(batch, "tst-cat1", "zbrand1")  # something else publishable
        summary = self.prepare(batch)
        excluded = {e["change_id"]: e for e in summary["excluded"]}
        self.assertEqual(excluded[change_id]["code"], "evidence_required")
        self.assertIn("specs", excluded[change_id]["reason"])
        self.assertNotIn("models_text,", excluded[change_id]["reason"])
        specs_src = self.source("tst-cat0", "zbrand0", field="specs", change_ids=[change_id])
        summary = self.prepare(batch)
        included = [i for i in summary["included"] if i["change_id"] == change_id]
        self.assertEqual(len(included), 1)
        self.assertEqual(set(included[0]["source_references"]), {models_src, specs_src})

    def test_wrong_brand_and_wrong_category_evidence_never_counts(self):
        batch = self.batch()
        other_brand = self.source("tst-cat0", "zbrand1")
        other_cat = self.source("tst-cat1", "zbrand0")
        existing_row = self.source("tst-cat0", "testbrand0")
        for ref in (other_brand, other_cat, existing_row):
            row = self.add(batch, entry("tst-cat0", "zbrand0", source_ids=[ref]))["results"][0]
            self.assertEqual(row["status"], "rejected", ref)
            self.assertIn("never counts for another", row["error"])
        change_id = self.propose_creation(batch, "tst-cat0", "zbrand0", evidence=False)
        for ref in (other_brand, other_cat, existing_row):
            with self.assertRaises(ContentError):
                proposals.review_batch(self.xpublisher, batch_id=batch, link_source_ids=[ref],
                                       link_to_change_ids=[change_id])
            with self.assertRaises(ContentError):
                sources.record_source(self.xpublisher, resource_id="supply:tst-cat1/zbrand0",
                                      title="TEST", status="verified", change_ids=[change_id])
        self.assertEqual(ContentChange.objects.get(uuid=change_id).sources.count(), 0)
        # ...and a creation's source is refused for an existing row's update.
        mine = self.source("tst-cat0", "zbrand0")
        result = proposals.propose(self.xpublisher, batch_id=batch, changes=[{
            "resource_id": "supply:tst-cat1/testbrand0", "values": {"source": "X"},
            "source_ids": [mine]}])
        self.assertEqual(result["results"][0]["status"], "rejected")
        self.assertIn("another catalogue entry", result["results"][0]["error"])

    def test_linking_through_review_and_record_source(self):
        batch = self.batch()
        change_id = self.propose_creation(batch, "tst-cat0", "zbrand0", evidence=False)
        ref = self.source("tst-cat0", "zbrand0")
        proposals.review_batch(self.xpublisher, batch_id=batch, link_source_ids=[ref],
                               link_to_change_ids=[change_id])
        ref2 = self.source("tst-cat0", "zbrand0", field="specs", change_ids=[change_id])
        linked = set(ContentChange.objects.get(uuid=change_id).sources.values_list(
            "reference", flat=True))
        self.assertEqual(linked, {ref, ref2})
        review = proposals.review_batch(self.xpublisher, batch_id=batch)
        row = [c for c in review["changes"] if c["change_id"] == change_id][0]
        self.assertEqual(row["relationship_now"], "not_associated")
        self.assertTrue(row["new_commercial_relationship"])

    def test_partial_evidence_is_flagged(self):
        batch = self.batch()
        ref = self.source("tst-cat0", "zbrand0", status="partially_verified")
        self.add(batch, entry("tst-cat0", "zbrand0", source_ids=[ref]))
        summary = self.prepare(batch)
        creation = summary["catalogue"]["B_new_commercial_relationships"]["relationships"][0]
        self.assertEqual(creation["evidence_status"], "partially_verified")
        self.assertEqual(len(summary["catalogue"]["D_unverified_or_conflicting"]
                             ["included_on_partial_evidence"]), 1)

    def test_conflicting_and_unconfirmed_evidence(self):
        batch = self.batch()
        good = self.source("tst-cat0", "zbrand0")
        bad = self.source("tst-cat0", "zbrand0", status="conflicting")
        self.add(batch, entry("tst-cat0", "zbrand0", source_ids=[good, bad]))
        with self.assertRaises(ContentError) as caught:
            self.prepare(batch)
        self.assertIn("conflicting", str(caught.exception))
        batch2 = self.batch()
        unconfirmed = self.source("tst-cat1", "zbrand0", status="requires_confirmation")
        self.add(batch2, entry("tst-cat1", "zbrand0", source_ids=[unconfirmed]))
        with self.assertRaises(ContentError):
            self.prepare(batch2)

    def test_superseded_evidence_no_longer_counts(self):
        batch = self.batch()
        old = self.source("tst-cat0", "zbrand0")
        change_id = self.add(batch, entry("tst-cat0", "zbrand0", source_ids=[old])
                             )["results"][0]["change_id"]
        self.prepare(batch)  # publishable now
        self.source("tst-cat0", "zbrand0", status="requires_confirmation", supersedes=old)
        self.assertEqual(TechnicalSource.objects.get(reference=old).status, "superseded")
        with self.assertRaises(ContentError):
            self.prepare(batch)
        self.assertEqual(ContentChange.objects.get(uuid=change_id).status, "proposed")

    def test_supersession_after_preparation_invalidates_the_confirmation(self):
        batch = self.batch()
        old = self.source("tst-cat0", "zbrand0")
        self.add(batch, entry("tst-cat0", "zbrand0", source_ids=[old]))
        summary = self.prepare(batch)
        self.source("tst-cat0", "zbrand0", supersedes=old)
        with self.assertRaises(ContentError) as caught:
            self.execute(summary)
        self.assertIn("evidence", str(caught.exception))
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))

    def test_pending_never_waives_models_evidence(self):
        batch = self.batch()
        self.add(batch, entry("tst-cat0", "zbrand0", pending=True))
        with self.assertRaises(ContentError):
            self.prepare(batch)
        batch2 = self.batch()
        models_only = self.source("tst-cat1", "zbrand0", field="models_text")
        self.add(batch2, entry("tst-cat1", "zbrand0", pending=True, source_ids=[models_only]))
        summary = self.prepare(batch2)  # specs hidden: models evidence is enough
        self.assertEqual(summary["included_count"], 1)
        self.assertEqual(summary["catalogue"]["E_pending_specification_states"][0]["pending"],
                         True)

    def test_tonnage_needs_its_own_or_whole_entry_evidence(self):
        batch = self.batch()
        models = self.source("tst-cat0", "zbrand0", field="models_text")
        specs = self.source("tst-cat0", "zbrand0", field="specs")
        self.add(batch, entry("tst-cat0", "zbrand0", nominal_tons_min="1.00",
                              nominal_tons_max="2.00", source_ids=[models, specs]))
        with self.assertRaises(ContentError) as caught:
            self.prepare(batch)
        self.assertIn("nominal_tons_min", str(caught.exception))

    def test_final_source_association_and_history(self):
        batch = self.batch()
        linked = self.source("tst-cat0", "zbrand0")
        unlinked_same_cell = self.source("tst-cat0", "zbrand0", status="requires_confirmation")
        other_cell = self.source("tst-cat1", "zbrand0")
        change_id = self.add(batch, entry("tst-cat0", "zbrand0", source_ids=[linked])
                             )["results"][0]["change_id"]
        result = self.execute(self.prepare(batch))
        supply = live_supply("tst-cat0", "zbrand0")
        self.assertEqual(result["created"][0]["supply_id"], supply.pk)
        # Explicit association (review round 2): only the source linked to the published
        # proposal moves; research of the same cell nobody linked stays pending and private.
        self.assertEqual(set(supply.technical_sources.values_list("reference", flat=True)),
                         {linked})
        unlinked = TechnicalSource.objects.get(reference=unlinked_same_cell)
        self.assertEqual((unlinked.supply_id, unlinked.category_id is not None), (None, True))
        self.assertIsNone(TechnicalSource.objects.get(reference=other_cell).supply_id)
        # Attribution and the link to the original proposal are preserved.
        src = TechnicalSource.objects.get(reference=linked)
        self.assertEqual(src.recorded_by_username, "xpublisher")
        self.assertIn(change_id, [str(c.uuid) for c in src.changes.all()])
        item = ContentOperation.objects.get(uuid=result["operation_id"]).items.get()
        self.assertEqual(set(item.source_references), {linked})
        listed = sources.list_sources(self.viewer, resource_id="supply:tst-cat0/zbrand0")
        self.assertEqual([s["source_id"] for s in listed["sources"]], [linked])

    def test_failed_publication_leaves_no_row_and_no_linked_evidence(self):
        batch = self.batch()
        ref = self.source("tst-cat0", "zbrand0")
        self.add(batch, entry("tst-cat0", "zbrand0", source_ids=[ref]))
        summary = self.prepare(batch)
        with mock.patch.object(operations, "_record", side_effect=RuntimeError("TEST crash")):
            with self.assertRaises(ContentError):
                self.execute(summary)
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))
        self.assertIsNone(TechnicalSource.objects.get(reference=ref).supply_id)
        op = ContentOperation.objects.get(uuid=summary["operation_id"])
        self.assertEqual(op.state, "failed")
        self.assertEqual(ContentChange.objects.filter(kind="create").get().status, "proposed")


# ================================================================ D. formatting
class FormattingTests(ExpansionTestCase):
    def validate(self, **fields):
        result = expansion.add_supply(self.expander, batch_id="", validate_only=True,
                                      entries=[{"category": "tst-cat0", "brand": "zbrand0",
                                                **fields}])
        return result["results"][0]

    def test_structured_groups_compile_with_the_exact_separator(self):
        row = self.validate(model_groups=[{"heading": "", "items": ["ZQ-1", "ZQ-2"]},
                                          {"heading": "Ducted", "items": ["ZQD-1"]}])
        self.assertEqual(row["values"]["models_text"], "ZQ-1 · ZQ-2 · Ducted: ZQD-1")
        groups = row["preview"]["rendered_groups"]
        self.assertEqual([g["items"] for g in groups], [["ZQ-1", "ZQ-2"], ["ZQD-1"]])

    def test_numeric_continuation_is_warned(self):
        row = self.validate(models_text="ZQ-100 · 200 · ZQ-300")
        codes = [i["code"] for i in row["formatting"]["models_text"]["issues"]]
        self.assertIn("numeric_continuation", codes)

    def test_specification_rows_and_btu_highlight(self):
        row = self.validate(models_text="ZQ-1",
                            specification_rows=["9,000 – 18,000 BTU/h", "R32 · Inverter"])
        self.assertEqual(row["values"]["specs"], "9,000 – 18,000 BTU/h\nR32 · Inverter")
        highlighted = [r["capacity_highlighted"]
                       for r in row["preview"]["rendered_specification_rows"]]
        self.assertEqual(highlighted, [True, False])

    def test_invalid_entries_are_rejected(self):
        cases = {
            "whitespace models": {"models_text": "   "},
            "multi-line models": {"models_text": "ZQ-1\nZQ-2"},
            "html": {"models_text": "<b>ZQ-1</b>"},
            "inverted range": {"models_text": "ZQ-1", "nominal_tons_min": "3",
                               "nominal_tons_max": "1"},
            "precision": {"models_text": "ZQ-1", "nominal_tons_min": "1.234"},
            "source type": {"models_text": "ZQ-1", "source_type": "rumour"},
            "malformed groups": {"model_groups": [{"heading": "A", "items": ["X"]},
                                                  {"heading": "", "items": ["Y"]}]},
            "empty group item": {"model_groups": [{"heading": "", "items": [""]}]},
            "both forms": {"models_text": "ZQ-1", "model_groups": [{"items": ["ZQ-2"]}]},
            "empty spec row": {"models_text": "ZQ-1", "specification_rows": ["a", ""]},
        }
        for name, fields in cases.items():
            with self.subTest(name):
                row = self.validate(**fields)
                self.assertEqual(row["status"], "rejected", row)

    @override_settings(OPAL_CONTENT_FORBIDDEN_TERMS=["Forbiddenname"])
    def test_forbidden_terms(self):
        row = self.validate(models_text="ZQ-1", specification_rows=["by forbiddenNAME"])
        self.assertEqual(row["status"], "rejected")
        self.assertNotIn("forbiddenNAME", row["error"])

    def test_legitimate_pending_state_and_null_tonnage(self):
        row = self.validate(models_text="ZQ-1", pending=True)
        self.assertEqual(row["status"], "valid")
        self.assertEqual(row["values"]["nominal_tons_min"], None)
        self.assertFalse(row["preview"]["specifications_shown"])
        self.assertTrue(row["preview"]["expected_public_rendering"]["en"]["pending_text_shown"])

    def test_published_rendering_is_ltr_english_on_the_arabic_pages(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        self.execute(self.prepare(batch))
        for url in ("/ar/products/tst-cat0/", "/ar/brands/zbrand0/", "/products/tst-cat0/",
                    "/brands/zbrand0/"):
            page = self.client.get(url)
            self.assertEqual(page.status_code, 200, url)
            html = page.content.decode()
            self.assertIn("ZQ-A100", html, url)
            self.assertIn('class="tech__data" dir="ltr" lang="en"', html, url)
            self.assertIn('<ul class="tech__specs" dir="ltr" lang="en">', html, url)


# ================================================================ E. publication
class PublicationTests(ExpansionTestCase):
    def mixed_batch(self):
        batch = self.batch()
        ids = {
            "c0": self.propose_creation(batch, "tst-cat0", "zbrand0", "A"),
            "c1": self.propose_creation(batch, "tst-cat0", "zbrand1", "B"),
            "c2": self.propose_creation(batch, "tst-cat1", "zbrand2", "C"),
        }
        upd = proposals.propose(self.xpublisher, batch_id=batch, changes=[
            {"resource_id": "supply:tst-cat0/testbrand0", "values": {"source": "TEST p.9"}},
            {"resource_id": "supply:tst-cat0/testbrand1", "values": {"source": "TEST p.10"}}])
        ids["u0"], ids["u1"] = [r["changes"][0]["change_id"] for r in upd["results"]]
        return batch, ids

    def test_bulk_mixed_publication(self):
        before = {s.pk: (s.category_id, s.brand_id, s.sort_order, s.models_text)
                  for s in Supply.objects.all()}
        # By pk: the fixture's two items have no sort_order, so the model's own ordering leaves
        # their relative order to PostgreSQL, and it changed with the physical layout of the table.
        know = list(KnowItem.objects.order_by("pk").values_list("pk", "title_en", "text_en"))
        brand_order = list(Brand.objects.values_list("slug", "sort_order"))
        batch, ids = self.mixed_batch()
        summary = self.prepare(batch)
        cat = summary["catalogue"]
        self.assertEqual(cat["human_readable"],
                         "2 existing catalogue entries will be updated. 3 new brand-category "
                         "relationships will be created. 2 catalogue categories will contain new "
                         "brands. No existing catalogue entry will be deleted.")
        self.assertEqual(cat["B_new_commercial_relationships"]["count"], 3)
        self.assertEqual(cat["deletions"], 0)
        self.assertIsNotNone(cat["B_new_commercial_relationships"]["confirmation_meaning"])
        for rel in cat["B_new_commercial_relationships"]["relationships"]:
            self.assertTrue(rel["new_commercial_relationship"])
            self.assertEqual(rel["commercial_availability"], "requires_commercial_confirmation")
            self.assertTrue(rel["sources"])
            self.assertIn(f"/products/{rel['category']}/", rel["public_locations"])
        result = self.execute(summary)
        self.assertEqual(len(result["created"]), 3)
        for (cat_slug, brand_slug, tag), key in zip(
                [("tst-cat0", "zbrand0", "A"), ("tst-cat0", "zbrand1", "B"),
                 ("tst-cat1", "zbrand2", "C")], ("c0", "c1", "c2")):
            row = live_supply(cat_slug, brand_slug)
            self.assertIn(f"ZQ-{tag}100", row.models_text)
            created = [c for c in result["created"] if c["change_id"] == ids[key]][0]
            self.assertEqual(created["supply_id"], row.pk)
            self.assertEqual(created["resource_id"], f"supply:{cat_slug}/{brand_slug}")
        self.assertEqual(live_supply("tst-cat0", "testbrand0").source, "TEST p.9")
        # Existing rows: ids, brands, categories, order and text preserved.
        for pk, (cat_id, brand_id, order, models) in before.items():
            row = Supply.objects.get(pk=pk)
            self.assertEqual((row.category_id, row.brand_id, row.sort_order, row.models_text),
                             (cat_id, brand_id, order, models))
        self.assertEqual(list(KnowItem.objects.order_by("pk").values_list("pk", "title_en", "text_en")), know)
        self.assertEqual(list(Brand.objects.values_list("slug", "sort_order")), brand_order)
        self.assertEqual(Supply.objects.count(), len(before) + 3)
        op = ContentOperation.objects.get(uuid=result["operation_id"])
        creates = op.items.filter(kind="create")
        self.assertEqual(creates.count(), 3)
        self.assertTrue(all(i.object_pk for i in creates))

    def test_selective_inclusion_and_exclusion(self):
        batch, ids = self.mixed_batch()
        summary = self.prepare(batch, exclude_brands=["zbrand1"])
        self.assertEqual({e["change_id"] for e in summary["excluded"]}, {ids["c1"]})
        self.assertTrue(summary["excluded"][0]["new_commercial_relationship"])
        summary = self.prepare(batch, exclude_categories=["tst-cat1"])
        self.assertEqual({e["change_id"] for e in summary["excluded"]}, {ids["c2"]})
        summary = self.prepare(batch, include_change_ids=[ids["c0"], ids["u0"]])
        self.assertEqual({i["change_id"] for i in summary["included"]}, {ids["c0"], ids["u0"]})
        summary = self.prepare(batch, exclude_change_ids=[ids["c2"]])
        self.execute(summary)
        self.assertIsNone(live_supply("tst-cat1", "zbrand2"))
        self.assertEqual(ContentChange.objects.get(uuid=ids["c2"]).status, "proposed")
        self.assertEqual(ContentChange.objects.get(uuid=ids["c0"]).status, "published")

    def test_confirmation_is_required(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        summary = self.prepare(batch)
        with self.assertRaises(ContentError):
            operations.execute(self.xpublisher, operation_id=summary["operation_id"],
                               confirmation_reference_given="", kind="publish",
                               oauth_client=self.oauth_client)
        with self.assertRaises(ContentError):
            operations.execute(self.xpublisher, operation_id=summary["operation_id"],
                               confirmation_reference_given="0" * 12, kind="publish",
                               oauth_client=self.oauth_client)
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))

    def test_duplicate_execution_and_lost_response_retry(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        summary = self.prepare(batch)
        revisions = ProductCategory.objects.get(slug="tst-cat0").revisions.count()
        first = self.execute(summary)
        again = self.execute(summary)
        self.assertTrue(again["idempotent_replay"])
        self.assertEqual(again["created"], first["created"])
        self.assertEqual(Supply.objects.filter(brand__slug="zbrand0").count(), 1)
        self.assertEqual(ProductCategory.objects.get(slug="tst-cat0").revisions.count(),
                         revisions + 1)
        op = ContentOperation.objects.get(uuid=summary["operation_id"])
        self.assertEqual(op.items.count(), 1)
        self.assertEqual(TechnicalSource.objects.filter(supply__brand__slug="zbrand0").count(), 1)

    def test_expired_and_replaced_confirmations(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        first = self.prepare(batch)
        second = self.prepare(batch)
        self.assertEqual(second["supersedes"], [first["reference"]])
        with self.assertRaises(ContentError):
            self.execute(first)
        ContentOperation.objects.filter(uuid=second["operation_id"]).update(
            expires=timezone.now() - timezone.timedelta(seconds=1))
        with self.assertRaises(ContentError) as caught:
            self.execute(second)
        self.assertIn("expired", str(caught.exception))
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))

    def test_changed_proposal_after_preparation(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0", "A")
        summary = self.prepare(batch)
        self.add(batch, entry("tst-cat0", "zbrand0", "B"))
        with self.assertRaises(ContentError) as caught:
            self.execute(summary)
        self.assertIn("withdrawn or replaced", str(caught.exception))
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))

    def test_changed_source_after_preparation(self):
        batch = self.batch()
        change_id = self.propose_creation(batch, "tst-cat0", "zbrand0")
        summary = self.prepare(batch)
        self.source("tst-cat0", "zbrand0", status="conflicting", change_ids=[change_id])
        with self.assertRaises(ContentError):
            self.execute(summary)
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))

    def test_relationship_created_in_the_admin_after_preparation(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        summary = self.prepare(batch)
        cat = ProductCategory.objects.get(slug="tst-cat0")
        content = cat.serializable_data()
        content["supplies"].append({"pk": None, "brand": self.zbrands[0].pk,
                                    "models_text": "ADMIN ZQ", "specs": "", "pending": True,
                                    "source": "", "source_type": "unknown",
                                    "nominal_tons_min": None, "nominal_tons_max": None,
                                    "sort_order": 99})
        cat.with_content_json(content).save_revision(user=self.publisher).publish()
        admin_row = live_supply("tst-cat0", "zbrand0")
        with self.assertRaises(ContentError) as caught:
            self.execute(summary)
        self.assertIn("already listed", str(caught.exception))
        self.assertEqual(Supply.objects.filter(brand__slug="zbrand0").count(), 1)
        self.assertEqual(live_supply("tst-cat0", "zbrand0").models_text, "ADMIN ZQ")
        self.assertEqual(live_supply("tst-cat0", "zbrand0").pk, admin_row.pk)
        # ...and a fresh preparation explains it and the review marks it stale.
        with self.assertRaises(ContentError) as caught:
            self.prepare(batch)
        self.assertIn("already listed", str(caught.exception))
        review = proposals.review_batch(self.xpublisher, batch_id=batch)
        self.assertEqual(review["changes"][0]["relationship_now"], "existing")

    def test_post_publication_audit(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        result = self.execute(self.prepare(batch))
        report = audit.audit_publication(self.viewer if False else self.xpublisher,
                                         operation_id=result["operation_id"])
        self.assertTrue(report["all_application_checks_passed"])
        item = report["items"][0]
        self.assertTrue(item["identity_verified"])
        self.assertEqual(item["duplicate_rows"], 0)
        self.assertTrue(item["sources_verified"])
        self.assertEqual(item["status"], "verified_in_application")
        self.assertTrue(item["rendering"]["ar"]["models_block_ltr_english"])
        self.assertEqual(item["editorial_findings"][0]["code"], "category_capacity_range_review")
        history = operations.history(self.xpublisher, resource_id="supply:tst-cat0/zbrand0")
        self.assertEqual(history["total"], 1)

    def test_capacity_range_is_never_changed(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        summary = self.prepare(batch)
        warnings = " ".join(summary["included"][0]["warnings"]).lower()
        self.assertIn("capacity range", warnings)
        self.execute(summary)
        self.assertEqual(ProductCategory.objects.get(slug="tst-cat0").capacity_range,
                         "9,000 – 24,000 BTU")


# ================================================================ F. Wagtail integrity
class WagtailIntegrityTests(ExpansionTestCase):
    def draft(self, mutate):
        cat = ProductCategory.objects.get(slug="tst-cat0")
        content = cat.serializable_data()
        mutate(content)
        cat.with_content_json(content).save_revision(user=self.other_publisher)
        return ProductCategory.objects.get(pk=cat.pk).latest_revision_id

    def test_unrelated_draft_is_preserved_and_receives_the_new_row(self):
        draft_rev = self.draft(lambda c: c.update(name_en="DRAFT ONLY name"))
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        summary = self.prepare(batch)
        self.assertTrue(summary["draft_preservation"])
        self.execute(summary)
        cat = ProductCategory.objects.get(slug="tst-cat0")
        self.assertEqual(cat.name_en, "TST Category 0")
        self.assertTrue(cat.has_unpublished_changes)
        self.assertNotEqual(cat.latest_revision_id, draft_rev)
        content = cat.latest_revision.content
        self.assertEqual(content["name_en"], "DRAFT ONLY name")
        created = live_supply("tst-cat0", "zbrand0")
        rows = [r for r in content["supplies"] if r.get("brand") == self.zbrands[0].pk]
        self.assertEqual([r["pk"] for r in rows], [created.pk])

    def test_draft_with_another_new_row_without_pk_is_kept(self):
        def add_zbrand1(content):
            content["supplies"].append({"pk": None, "brand": self.zbrands[1].pk,
                                        "models_text": "DRAFT ZQ-Z1", "specs": "",
                                        "pending": True, "source": "", "source_type": "unknown",
                                        "nominal_tons_min": None, "nominal_tons_max": None,
                                        "sort_order": 50})
        self.draft(add_zbrand1)
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        self.execute(self.prepare(batch))
        self.assertIsNone(live_supply("tst-cat0", "zbrand1"))  # the draft row stays a draft
        content = ProductCategory.objects.get(slug="tst-cat0").latest_revision.content
        by_brand = {r["brand"]: r for r in content["supplies"]}
        self.assertEqual(by_brand[self.zbrands[1].pk]["models_text"], "DRAFT ZQ-Z1")
        self.assertIsNone(by_brand[self.zbrands[1].pk]["pk"])
        self.assertEqual(by_brand[self.zbrands[0].pk]["pk"], live_supply("tst-cat0", "zbrand0").pk)

    def test_draft_adding_the_same_relationship_is_a_conflict(self):
        def add_zbrand0(content):
            content["supplies"].append({"pk": None, "brand": self.zbrands[0].pk,
                                        "models_text": "DRAFT ZQ", "specs": "", "pending": True,
                                        "source": "", "source_type": "unknown",
                                        "nominal_tons_min": None, "nominal_tons_max": None,
                                        "sort_order": 50})
        draft_rev = self.draft(add_zbrand0)
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        with self.assertRaises(ContentError) as caught:
            self.prepare(batch)
        self.assertIn("unpublished draft", str(caught.exception))
        cat = ProductCategory.objects.get(slug="tst-cat0")
        self.assertEqual(cat.latest_revision_id, draft_rev)
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))

    def test_draft_created_after_preparation_invalidates_the_confirmation(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        summary = self.prepare(batch)
        self.draft(lambda c: c.update(lead_en="DRAFT lead"))
        with self.assertRaises(ContentError):
            self.execute(summary)
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))

    def test_scheduled_category_is_refused(self):
        cat = ProductCategory.objects.get(slug="tst-cat0")
        rev = cat.save_revision(user=self.publisher)
        rev.approved_go_live_at = timezone.now() + timezone.timedelta(days=1)
        rev.save()
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        with self.assertRaises(ContentError) as caught:
            self.prepare(batch)
        self.assertIn("scheduled", str(caught.exception))

    def test_identity_mapping_does_not_depend_on_id_order(self):
        """Regression: rows are matched to proposals by category + brand. The new rows are put
        in REVERSE order before saving, so the database hands out ids in the opposite order to
        the proposals; a mapping by sorted ids would swap the brands."""
        batch = self.batch()
        ids = [self.propose_creation(batch, "tst-cat0", f"zbrand{n}", tag=f"T{n}")
               for n in range(3)]
        real = engine._apply_to_content

        def reversed_creations(content, patches, *, created_pks=None):
            real(content, patches, created_pks=created_pks)
            if created_pks is None:
                rows = content.get("supplies", [])
                new = [r for r in rows if r.get("pk") is None]
                orders = [r.get("sort_order") for r in new]
                for row, order in zip(new[::-1], orders):
                    row["sort_order"] = order  # rows are saved in sort_order order
                content["supplies"] = [r for r in rows if r.get("pk") is not None] + new[::-1]

        with mock.patch.object(engine, "_apply_to_content", reversed_creations):
            result = self.execute(self.prepare(batch))
        rows = {n: live_supply("tst-cat0", f"zbrand{n}") for n in range(3)}
        self.assertLess(rows[2].pk, rows[0].pk)  # ids really were handed out in reverse
        by_change = {c["change_id"]: c for c in result["created"]}
        for n, change_id in enumerate(ids):
            self.assertIn(f"ZQ-T{n}100", rows[n].models_text)
            self.assertEqual(by_change[change_id]["supply_id"], rows[n].pk)
            self.assertEqual(by_change[change_id]["resource_id"], f"supply:tst-cat0/zbrand{n}")
            item = ContentOperation.objects.get(uuid=result["operation_id"]).items.get(
                change__uuid=change_id)
            self.assertEqual(item.object_pk, rows[n].pk)
            self.assertEqual(set(item.source_references),
                             set(rows[n].technical_sources.values_list("reference", flat=True)))

    def test_admin_form_opened_before_a_creation_is_refused(self):
        from django.urls import reverse
        from sitecontent.tests.test_admin_concurrency import form_data
        cat = ProductCategory.objects.get(slug="tst-cat0")
        url = reverse("wagtailsnippets_catalog_productcategory:edit", args=[cat.pk])
        self.client.force_login(self.publisher)
        opened = form_data(self.client.get(url))
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        result = self.execute(self.prepare(batch))
        stale = self.client.post(url, {**opened, "action-publish": "action-publish"})
        self.assertEqual(stale.status_code, 200)
        self.assertContains(stale, "changed through Content MCP")
        self.assertContains(stale, result["reference"])
        self.assertEqual(live_supply("tst-cat0", "zbrand0").pk, result["created"][0]["supply_id"])
        # A form opened now includes the new row, and saving it keeps the row.
        fresh = form_data(self.client.get(url))
        saved = self.client.post(url, {**fresh, "action-publish": "action-publish"})
        self.assertEqual(saved.status_code, 302, saved.content[:2000])
        self.assertEqual(live_supply("tst-cat0", "zbrand0").pk, result["created"][0]["supply_id"])

    def test_faq_creation_still_works(self):
        batch = self.batch()
        proposals.add_faq(self.xpublisher, batch_id=batch, question_en="TEST new question?",
                          answer_en="TEST answer.", question_ar="سؤال اختبار؟",
                          answer_ar="إجابة اختبار.", oauth_client=self.oauth_client)
        result = self.execute(self.prepare(batch))
        from core.models import FaqItem
        faq = FaqItem.objects.get(question_en="TEST new question?")
        self.assertEqual(result["applied"][0]["resource_id"], f"faq:{faq.pk}")
        self.assertEqual(result["created"], [])


# ================================================================ G. security and permissions
class SecurityTests(ExpansionTestCase):
    @override_settings(OPAL_MCP_CATALOGUE_EXPANSION_ENABLED=False)
    def test_flag_disabled(self):
        batch = self.batch()
        with self.assertRaises(ContentDisabled):
            self.add(batch, entry("tst-cat0", "zbrand0"))
        with self.assertRaises(ContentDisabled):
            self.source("tst-cat0", "zbrand0")
        listing = self.rpc("tools/list", access=self.xtoken()).json()["result"]["tools"]
        names = {t["name"] for t in listing}
        self.assertNotIn("opal_content_add_supply", names)
        self.assertIn("opal_content_catalogue_matrix", names)  # read-only stays
        text = self.fails(self.xtoken(), "opal_content_add_supply", batch_id=batch,
                          entries=[entry("tst-cat0", "zbrand0")])
        self.assertIn("switched off", text)
        caps = self.ok(self.xtoken(), "opal_content_capabilities")
        supply = [r for r in caps["resource_types"] if r["resource_type"] == "supply"][0]
        self.assertNotIn("create", supply["operations"])
        self.assertFalse(caps["catalogue_expansion"]["enabled"])

    def test_flag_turned_off_after_preparation_refuses_execution(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        summary = self.prepare(batch)
        with override_settings(OPAL_MCP_CATALOGUE_EXPANSION_ENABLED=False):
            with self.assertRaises(ContentDisabled):
                self.execute(summary)
            # ...and a new preparation excludes the creation, saying why.
            with self.assertRaises(ContentError) as caught:
                self.prepare(batch)
            self.assertIn("switched off", str(caught.exception))
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))
        self.assertEqual(ContentOperation.objects.get(uuid=summary["operation_id"]).state,
                         "cancelled")  # superseded by the newer (failed) preparation

    @override_settings(OPAL_MCP_CONTENT_ENABLED=False)
    def test_parent_content_flag_disabled(self):
        from sitecontent.permissions import expansion_enabled
        self.assertFalse(expansion_enabled())
        with self.assertRaises(ContentDisabled):
            self.add("x", entry("tst-cat0", "zbrand0"))

    def test_old_token_without_expand_scope(self):
        old = self.token(self.xpublisher)  # every content scope, granted before content:expand
        names = {t["name"] for t in self.rpc("tools/list", access=old).json()["result"]["tools"]}
        self.assertNotIn("opal_content_add_supply", names)
        response = self.call(old, "opal_content_add_supply", batch_id="x",
                             entries=[entry("tst-cat0", "zbrand0")])
        self.assertEqual(response.status_code, 403)
        text = self.fails(old, "opal_content_record_source", resource_id="supply:tst-cat0/zbrand0",
                          title="TEST", status="verified")
        self.assertIn("content:expand", text)
        # A creation prepared through a token with the scope cannot be prepared or published
        # through one without it.
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        text = self.fails(old, "opal_content_prepare_publication", batch_id=batch)
        self.assertIn("content:expand", text)
        summary = self.ok(self.xtoken(), "opal_content_prepare_publication", batch_id=batch)
        text = self.fails(old, "opal_content_publish", operation_id=summary["operation_id"],
                          confirmation_reference=summary["confirmation_reference"])
        self.assertIn("content:expand", text)
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))
        matrix = self.ok(old, "opal_content_catalogue_matrix", brand="zbrand0")
        self.assertFalse(matrix["expansion"]["you_may_propose"])

    def test_missing_django_permission(self):
        batch = self.batch(self.editor)
        with self.assertRaises(ContentPermissionRefused) as caught:
            self.add(batch, entry("tst-cat0", "zbrand0"), user=self.editor)
        self.assertIn("expand_catalogue", str(caught.exception))
        text = self.fails(self.xtoken(self.editor), "opal_content_add_supply", batch_id=batch,
                          entries=[entry("tst-cat0", "zbrand0")])
        self.assertIn("Catalogue expanders", text)

    def test_ai_editor_proposes_but_cannot_publish(self):
        batch = self.batch(self.expander)
        self.propose_creation(batch, "tst-cat0", "zbrand0", user=self.expander)
        with self.assertRaises(ContentPermissionRefused):
            self.prepare(batch, user=self.expander)

    def test_publisher_without_expansion_publishes_only_ordinary_updates_and_is_told(self):
        batch = self.batch()
        creation = self.propose_creation(batch, "tst-cat0", "zbrand0")
        update = proposals.propose(self.xpublisher, batch_id=batch, changes=[{
            "resource_id": "supply:tst-cat0/testbrand0", "values": {"source": "TEST p.3"}}]
        )["results"][0]["changes"][0]["change_id"]
        summary = self.prepare(batch, user=self.publisher)
        self.assertEqual([i["change_id"] for i in summary["included"]], [update])
        excluded = summary["excluded"][0]
        self.assertEqual((excluded["change_id"], excluded["code"]),
                         (creation, "expansion_not_authorised"))
        self.assertTrue(summary["catalogue"]["restrictions"])
        self.assertIn("0 new brand-category relationships",
                      summary["catalogue"]["human_readable"])
        self.execute(summary, user=self.publisher)
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))

    def test_permission_revocation_after_preparation(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        summary = self.prepare(batch)
        self.xpublisher.user_permissions.remove(perm("sitecontent.expand_catalogue"))
        user = User.objects.get(pk=self.xpublisher.pk)
        with self.assertRaises(ContentPermissionRefused):
            self.execute(summary, user=user)
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))
        self.assertEqual(ContentOperation.objects.get(uuid=summary["operation_id"]).state,
                         "prepared")

    def test_native_permission_revocation_after_preparation(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        summary = self.prepare(batch)
        self.xpublisher.user_permissions.remove(perm("catalog.publish_productcategory"))
        with self.assertRaises(ContentError):
            self.execute(summary, user=User.objects.get(pk=self.xpublisher.pk))
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))

    def test_cross_user_and_cross_client_substitution(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        summary = self.prepare(batch)
        with self.assertRaises(ContentNotFound):
            self.execute(summary, user=self.xpublisher2)
        with self.assertRaises(ContentError):
            self.execute(summary, client=self.other_client)
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))

    def test_batch_of_another_editor_cannot_be_written(self):
        batch = self.batch(self.expander)
        with self.assertRaises(ContentNotFound):  # another editor's batch does not exist for them
            self.add(batch, entry("tst-cat0", "zbrand0"), user=self.expander2)
        with self.assertRaises(ContentNotFound):
            proposals.review_batch(self.expander2, batch_id=batch)

    def test_consent_page_offers_expansion_only_when_possible(self):
        for user, offered in ((self.xpublisher, True), (self.expander, True),
                              (self.publisher, False), (self.editor, False)):
            url = self.consent_url()[0]
            self.client.force_login(user)
            page = self.client.get(url)
            self.assertEqual(page.status_code, 200)
            self.assertEqual("grant_content_expand" in page.content.decode(), offered, user)
        with override_settings(OPAL_MCP_CATALOGUE_EXPANSION_ENABLED=False):
            self.client.force_login(self.xpublisher)
            page = self.client.get(self.consent_url()[0])
            self.assertNotIn("grant_content_expand", page.content.decode())

    def test_expand_scope_is_granted_only_by_its_own_box(self):
        _, granted = self.connect(self.xpublisher, {"grant_content": "yes",
                                                    "grant_content_publish": "yes"},
                                  scope=f"gallery:read {ALL_WITH_EXPAND}")
        self.assertNotIn("content:expand", granted)  # asking is not consenting
        _, granted = self.connect(self.xpublisher, {"grant_content": "yes",
                                                    "grant_content_expand": "yes"})
        self.assertIn("content:expand", granted)
        _, granted = self.connect(self.xpublisher, {"grant_content_expand": "yes"})
        self.assertNotIn("content:expand", granted)  # meaningless without the content box
        _, granted = self.connect(self.publisher, {"grant_content": "yes",
                                                   "grant_content_expand": "yes"})
        self.assertNotIn("content:expand", granted)  # the account lacks the role

    def test_content_permissions_command(self):
        out = StringIO()
        call_command("content_permissions", stdout=out)
        text = out.getvalue()
        self.assertIn("Catalogue expanders", text)
        self.assertIn("sitecontent.expand_catalogue", text)
        self.assertIn("Dry run", text)
        self.assertFalse(Group.objects.filter(name="Catalogue expanders").exists())
        call_command("content_permissions", "--apply", stdout=StringIO())
        group = Group.objects.get(name="Catalogue expanders")
        self.assertEqual([f"{p.content_type.app_label}.{p.codename}"
                          for p in group.permissions.all()], ["sitecontent.expand_catalogue"])
        self.assertFalse(group.user_set.exists())
        for name in ("Content viewers", "Content editors", "Content publishers"):
            self.assertFalse(Group.objects.get(name=name).permissions.filter(
                codename="expand_catalogue").exists())


# ================================================================ I. restoration
class RestorationTests(ExpansionTestCase):
    def test_creation_only_publication_cannot_be_restored(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        result = self.execute(self.prepare(batch))
        with self.assertRaises(ContentError) as caught:
            operations.prepare_restoration(self.xrestorer, operation_id=result["operation_id"],
                                           oauth_client=self.oauth_client)
        self.assertIn("not authorised", str(caught.exception))
        self.assertIsNotNone(live_supply("tst-cat0", "zbrand0"))

    def test_mixed_publication_restores_updates_and_keeps_creations(self):
        batch = self.batch(self.xrestorer)
        self.propose_creation(batch, "tst-cat0", "zbrand0", user=self.xrestorer)
        proposals.propose(self.xrestorer, batch_id=batch, changes=[{
            "resource_id": "supply:tst-cat0/testbrand0", "values": {"source": "TEST p.7"}}])
        result = self.execute(self.prepare(batch, user=self.xrestorer), user=self.xrestorer)
        summary = operations.prepare_restoration(self.xrestorer,
                                                 operation_id=result["operation_id"],
                                                 oauth_client=self.oauth_client)
        scope = summary["restoration_scope"]
        self.assertFalse(scope["complete"])
        self.assertEqual(scope["non_restorable_creations"], ["supply:tst-cat0/zbrand0"])
        self.assertIn("cannot be removed", scope["note"])
        self.assertEqual([i["resource_id"] for i in summary["included"]],
                         ["supply:tst-cat0/testbrand0"])
        self.execute(summary, user=self.xrestorer, kind="restore")
        self.assertEqual(live_supply("tst-cat0", "testbrand0").source, "TEST catalogue p.1")
        self.assertIsNotNone(live_supply("tst-cat0", "zbrand0"))

    def test_later_edit_of_a_created_entry_restores_normally(self):
        batch = self.batch(self.xrestorer)
        self.propose_creation(batch, "tst-cat0", "zbrand0", user=self.xrestorer)
        self.execute(self.prepare(batch, user=self.xrestorer), user=self.xrestorer)
        created = live_supply("tst-cat0", "zbrand0")
        original = created.models_text
        batch2 = self.batch(self.xrestorer)
        result = proposals.propose(self.xrestorer, batch_id=batch2, changes=[{
            "resource_id": "supply:tst-cat0/zbrand0",
            "model_groups": [{"heading": "Inverter", "items": ["ZQ-NEW1"]}]}])
        change_id = result["results"][0]["changes"][0]["change_id"]
        sources.record_source(self.xrestorer, resource_id="supply:tst-cat0/zbrand0", title="TEST",
                              status="verified", change_ids=[change_id])
        edit = self.execute(self.prepare(batch2, user=self.xrestorer), user=self.xrestorer)
        restore = operations.prepare_restoration(self.xrestorer, operation_id=edit["operation_id"],
                                                 oauth_client=self.oauth_client)
        self.assertTrue(restore["restoration_scope"]["complete"])
        self.execute(restore, user=self.xrestorer, kind="restore")
        self.assertEqual(live_supply("tst-cat0", "zbrand0").models_text, original)
        self.assertEqual(live_supply("tst-cat0", "zbrand0").pk, created.pk)


# ================================================================ J. backward compatibility
class CompatibilityTests(ExpansionTestCase):
    def test_capabilities_advertise_create_only_when_enabled(self):
        caps = self.ok(self.xtoken(), "opal_content_capabilities")
        supply = [r for r in caps["resource_types"] if r["resource_type"] == "supply"][0]
        self.assertIn("create", supply["operations"])
        self.assertNotIn("delete", supply["operations"])
        self.assertTrue(caps["your_permissions"]["publish_new_relationships"])
        self.assertTrue(caps["catalogue_expansion"]["you_may_propose"])

    def test_missing_cell_message_explains_the_difference(self):
        text = self.fails(self.xtoken(), "opal_content_get", resource_id="supply:tst-cat0/zbrand0")
        self.assertIn("not_associated", text)
        self.assertIn("says nothing about whether the manufacturer", text)

    def test_legacy_sources_still_count_for_updates(self):
        batch = self.batch()
        result = proposals.propose(self.xpublisher, batch_id=batch, changes=[{
            "resource_id": "supply:tst-cat0/testbrand0",
            "model_groups": [{"heading": "Inverter", "items": ["ZX-LEGACY1"]}]}])
        change_id = result["results"][0]["changes"][0]["change_id"]
        ref = sources.record_source(self.xpublisher, resource_id="supply:tst-cat0/testbrand0",
                                    title="TEST", status="verified",
                                    change_ids=[change_id])["source"]["source_id"]
        TechnicalSource.objects.filter(reference=ref).update(category=None, brand=None)
        self.execute(self.prepare(batch))
        self.assertIn("ZX-LEGACY1", live_supply("tst-cat0", "testbrand0").models_text)

    def test_gallery_only_token_sees_no_content_tools(self):
        access = self.token(self.xpublisher, scope="gallery:read gallery:write")
        names = {t["name"] for t in self.rpc("tools/list", access=access).json()["result"]["tools"]}
        self.assertFalse(any(n.startswith("opal_content_") for n in names))

    def test_end_to_end_through_json_rpc(self):
        access = self.xtoken()
        batch = self.ok(access, "opal_content_create_batch", title="TEST")["batch_id"]
        src = self.ok(access, "opal_content_record_source", resource_id="supply:tst-cat0/zbrand0",
                      title="TEST catalogue", status="verified")["source"]["source_id"]
        added = self.ok(access, "opal_content_add_supply", batch_id=batch,
                        entries=[entry("tst-cat0", "zbrand0", source_ids=[src])])
        self.assertEqual(added["counts"], {"proposed": 1})
        summary = self.ok(access, "opal_content_prepare_publication", batch_id=batch)
        self.assertIn("SEPARATELY", summary["next_step"])
        result = self.ok(access, "opal_content_publish", operation_id=summary["operation_id"],
                         confirmation_reference=summary["confirmation_reference"])
        self.assertEqual(len(result["created"]), 1)
        json.dumps(result)


# ================================================================ review findings (regressions)
class ReviewFindingTests(ExpansionTestCase):
    def test_pending_cell_evidence_is_private_to_its_recorder_and_publishers(self):
        ref = self.source("tst-cat0", "zbrand0", user=self.expander)
        rid = "supply:tst-cat0/zbrand0"
        self.assertEqual(sources.list_sources(self.expander2, resource_id=rid)["sources"], [])
        self.assertEqual(sources.list_sources(self.viewer, resource_id=rid)["sources"], [])
        self.assertEqual([s["source_id"] for s in sources.list_sources(
            self.expander, resource_id=rid)["sources"]], [ref])
        self.assertEqual([s["source_id"] for s in sources.list_sources(
            self.xpublisher, resource_id=rid)["sources"]], [ref])

    def test_evidence_cannot_be_linked_to_another_editors_proposal(self):
        batch = self.batch(self.expander)
        change_id = self.propose_creation(batch, "tst-cat0", "zbrand0", user=self.expander,
                                          evidence=False)
        with self.assertRaises(ContentPermissionRefused):
            self.source("tst-cat0", "zbrand0", user=self.expander2, status="conflicting",
                        change_ids=[change_id])
        self.assertEqual(ContentChange.objects.get(uuid=change_id).sources.count(), 0)
        self.source("tst-cat0", "zbrand0", change_ids=[change_id])  # a publisher reviewing it

    def test_evidence_of_a_deleted_entry_never_becomes_creation_evidence(self):
        ref = sources.record_source(self.xpublisher, resource_id="supply:tst-cat0/testbrand0",
                                    title="TEST", status="verified")["source"]["source_id"]
        src = TechnicalSource.objects.get(reference=ref)
        self.assertIsNone(src.category_id)  # identified by its entry only
        Supply.objects.filter(category__slug="tst-cat0", brand__slug="testbrand0").delete()
        src.refresh_from_db()
        self.assertIsNone(src.supply_id)
        row = self.add(self.batch(), entry("tst-cat0", "testbrand0", source_ids=[ref]))
        self.assertEqual(row["results"][0]["status"], "rejected")
        listed = sources.list_sources(self.xpublisher, resource_id="supply:tst-cat0/testbrand0")
        self.assertEqual(listed["sources"], [])

    def test_linked_sources_lose_their_pending_identity(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        self.execute(self.prepare(batch))
        src = TechnicalSource.objects.get(supply__category__slug="tst-cat0",
                                          supply__brand__slug="zbrand0")
        self.assertEqual((src.category_id, src.brand_id), (None, None))

    def test_an_unlinked_cell_source_after_preparation_neither_blocks_nor_moves(self):
        # Superseded by the product decision of review round 2 (explicit evidence association):
        # research nobody linked to the proposal is not part of what the confirmation binds,
        # and is not attached to the published entry. A change to the LINKED evidence still
        # invalidates the confirmation (test_expansion_hardening).
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        summary = self.prepare(batch)
        stray = self.source("tst-cat0", "zbrand0", status="conflicting")  # not linked
        self.execute(summary)
        self.assertIsNotNone(live_supply("tst-cat0", "zbrand0"))
        src = TechnicalSource.objects.get(reference=stray)
        self.assertEqual((src.supply_id, src.category_id is not None), (None, True))

    def test_identical_retry_with_sources_is_unchanged(self):
        batch = self.batch()
        ref = self.source("tst-cat0", "zbrand0")
        first = self.add(batch, entry("tst-cat0", "zbrand0", source_ids=[ref]))["results"][0]
        again = self.add(batch, entry("tst-cat0", "zbrand0", source_ids=[ref]))["results"][0]
        self.assertEqual(again["status"], "unchanged")
        self.assertEqual(again["change_id"], first["change_id"])

    def test_the_same_cell_twice_in_one_call_is_rejected(self):
        result = self.add(self.batch(), entry("tst-cat0", "zbrand0", "A"),
                          entry("tst-cat0", "zbrand0", "B"))
        self.assertEqual([r["status"] for r in result["results"]], ["proposed", "rejected"])
        self.assertEqual(ContentChange.objects.get(kind="create").status, "proposed")

    def test_summary_sentence_for_one_creation_and_for_none(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        self.assertEqual(self.prepare(batch)["catalogue"]["human_readable"],
                         "0 existing catalogue entries will be updated. 1 new brand-category "
                         "relationship will be created. 1 catalogue category will contain a new "
                         "brand. No existing catalogue entry will be deleted.")
        batch2 = self.batch()
        proposals.propose(self.xpublisher, batch_id=batch2, changes=[{
            "resource_id": "supply:tst-cat0/testbrand0", "values": {"source": "TEST p.4"}}])
        self.assertEqual(self.prepare(batch2)["catalogue"]["human_readable"],
                         "1 existing catalogue entry will be updated. 0 new brand-category "
                         "relationships will be created. No existing catalogue entry will be "
                         "deleted.")
